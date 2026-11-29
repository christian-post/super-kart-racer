import traceback
from enum import Enum, auto
from pathlib import Path
import pygame as pg

from src.scenes.scene import Scene
from src.render import Mode7
from src.camera import Camera, FollowMode, OrbitMode
from src.course import Course
from src.sprites import Player, TrafficLight, AI_Kart, Kart, OilSpill
from src.sprites.billboard_factory import create_billboard
from src.standings import RaceStandings
from src.hud import HUD, LAP_COMPLETED
from src.particle import Particle
from src.speed_lines import SpeedLines
from src.shrink_effects import ShrinkEffects
from src.game_mode import GameMode
import src.utils as utils


vec = pg.math.Vector2


class RacePhase(Enum):
    COUNTDOWN = auto()  # traffic light, no control
    RACING = auto()     # player has control
    FINISHED = auto()   # results over the running scene


class Race(Scene):
    def __init__(self, game, course_name="track2", kart_name="kart2", **kwargs):
        super().__init__(game)
        self.course_name = course_name
        self.kart_name = kart_name
        self.mode = game.mode
        self.phase = RacePhase.COUNTDOWN

        # read by HUD
        self.race_time = 0.0
        self.lap_start_time = 0.0
        self.lap_times = []  # store all lap times
        self.new_race_record = False  # set on finish in time trial
        self.new_lap_record = False
        self.results_scroll_time = 0.0  # lap list scrolling on the finish screen
        self.current_lap = 1
        self.current_checkpoint = 0

        self.course = None
        self.player = None
        self.map = None
        self.camera = None
        self.hud = None
        self.traffic_light = None
        self.checkpoints = []
        self.num_checkpoints = 0
        self.standings = None
        self.speed_lines = None
        self.shrink_effects = None


    def startup(self):
        # sprites, Mode7 and Course queries reach the race objects through game
        self.game.all_sprites = pg.sprite.Group()
        self.game.billboards = pg.sprite.Group()
        self.game.started = False
        self.game.course = None
        self.game.standings = None

        try:
            self.course = Course(
                Path(self.game.assets_folder, "courses"), 
                self.course_name
                )
        except Exception:
            traceback.print_exc()
        self.game.course = self.course

        self.player = self.game.player = Player(self.game, self.kart_name)
        self.traffic_light = TrafficLight(self.game, (100, 60))
        self.map = self.game.map = Mode7(self.game, self.course.image if self.course else None)
        self.camera = self.game.camera = Camera(self.game, target=self.player)

        if self.course:
            start_pos = self.course.get_start_position(self.game.config["Gameplay.player_start_pos"])
            if start_pos is not None:
                self.player.pos = start_pos
            self.checkpoints = self.course.game_object_data.get("checkpoints", [])
            self.num_checkpoints = max(
                (obj.properties.get("number", 0) for obj in self.checkpoints), default=0)
            
            for obj in self.course.game_object_data.get("sprites", []):
                if obj.type != "billboard":
                    continue
                if obj.name == "itembox" and not self.mode.has_items:
                    continue
                create_billboard(self.game, obj)
                    
            # AI karts on grid positions 1-3, all karts the player didn't pick
            if len(self.course.path_points) > 1 and self.mode.has_opponents:
                ai_kart_names = [name for name in self.game.kart_names
                                 if name != self.kart_name]
                for position, kart_name in enumerate(ai_kart_names, start=1):
                    start_pos = self.course.get_start_position(position)
                    if start_pos is None:
                        continue
                    AI_Kart(self.game, self.course.path_points, kart_name,
                                 start_pos, self.player.angle)

                finish = next((c for c in self.checkpoints if c.name == "finish"), None)
                if finish is not None:
                    finish_center = sum((vec(p) for p in finish.points), vec()) / len(finish.points)
                    self.standings = self.game.standings = RaceStandings(
                        self.course.path_points,
                        finish_center, self.course.max_laps
                        )
                    for kart in self.game.billboards:
                        if isinstance(kart, Kart):
                            self.standings.add_kart(kart, auto_finish=kart is not self.player)

        # HUD reads lap/time/player/course from the race scene
        self.hud = HUD(self, self.course.tiled_map if self.course else None)
        self.speed_lines = SpeedLines(self.game)
        self.shrink_effects = self.game.shrink_effects = ShrinkEffects(self.game)


    def cleanup(self):
        self.game.engine_channel.stop()
        self.game.all_sprites.empty()
        self.game.billboards.empty()
        self.game.started = False


    def get_event(self, event):
        self.hud.handle_event(event)
        if event.type != pg.KEYDOWN:
            return
        if event.key == pg.K_ESCAPE:
            if self.mode == GameMode.GRAND_PRIX:
                self.game.grand_prix = None
                self.game.switch_scene("ModeSelect")
            else:
                self.game.switch_scene("CourseSelect")
        elif event.key == pg.K_RETURN and self.phase == RacePhase.FINISHED:
            if self.mode == GameMode.GRAND_PRIX:
                ranking = self.standings.ranking() if self.standings else [self.player]
                self.game.grand_prix.add_race_results([kart.name for kart in ranking])
                self.game.push_scene("GrandPrixResults", race=self)
            else:
                self.game.switch_scene("CourseSelect")
        elif (event.key == pg.K_i and self.phase == RacePhase.RACING
              and self.mode.has_items and not self.player.is_rescued):
            self.player.use_item()
            
        # Debug functions
        elif event.key == pg.K_t:  # debug: turbo
            self.player.apply_effect("maxturbo")
        elif event.key == pg.K_y:  # debug: oil
            OilSpill(self.game, self.player)
        elif event.key == pg.K_u:  # debug: shrink the player
            self.player.apply_effect("shrink")
            self.shrink_effects.trigger_lightning([self.player])
        elif event.key == pg.K_c:  # debug: toggle camera mode
            if isinstance(self.camera.mode, OrbitMode):
                self.camera.set_mode(FollowMode())
            else:
                self.camera.set_mode(OrbitMode())


    def check_lap_progress(self):
        for checkpoint in self.checkpoints:
            if not utils.point_in_polygon(self.player.pos, checkpoint.points):
                continue
            if checkpoint.name == "finish" and self.current_checkpoint == self.num_checkpoints:
                # show the lap time in the HUD
                lap_time = self.race_time - self.lap_start_time
                pg.event.post(
                    pg.event.Event(LAP_COMPLETED,
                    lap=self.current_lap,
                    lap_time=lap_time)
                )
                self.lap_times.append(lap_time)
                self.lap_start_time = self.race_time
                self.current_lap += 1
                self.current_checkpoint = 0
            elif checkpoint.name == "checkpoint":
                number = checkpoint.properties.get("number")
                if number == self.current_checkpoint + 1:
                    self.current_checkpoint = number


    def hand_player_to_ai(self):
        # no path on this course -> player just stays frozen
        if not self.course or len(self.course.path_points) <= 1:
            return
        old_player = self.player
        ai_kart = AI_Kart(self.game, self.course.path_points, self.kart_name,
                               old_player.pos, old_player.angle)
        ai_kart.vel = old_player.vel.copy()
        old_player.stop_engine_sound()
        old_player.kill()
        if self.standings:
            self.standings.replace_kart(old_player, ai_kart)
        self.camera.target = ai_kart
        self.player = self.game.player = ai_kart


    def update(self, dt):
        self.map.update(dt)

        if self.phase == RacePhase.COUNTDOWN:
            self.game.all_sprites.update(dt)
            self.game.billboards.update(dt)
            if self.traffic_light.done:
                self.phase = RacePhase.RACING
                self.game.started = True

        elif self.phase == RacePhase.RACING:
            self.race_time += dt
            self.game.all_sprites.update(dt)
            self.game.billboards.update(dt)
            if self.standings:
                self.standings.update(dt)
            self.speed_lines.update(dt, self.player.speed_factor)

            self.check_lap_progress()
            if self.current_lap > self.course.max_laps:
                self.phase = RacePhase.FINISHED
                if self.standings:
                    self.standings.mark_finished(self.player)
                if self.mode == GameMode.TIME_TRIAL:
                    self.new_race_record, self.new_lap_record = self.game.records.submit(
                        self.course_name, self.kart_name, self.race_time, self.lap_times)
                # replace player with AI kart
                self.hand_player_to_ai()
                self.camera.set_mode(OrbitMode(speed=self.game.config["Visuals.camera_orbit_speed"]))

        elif self.phase == RacePhase.FINISHED:
            # world keeps running, player kart is now AI driven
            self.results_scroll_time += dt
            self.game.all_sprites.update(dt)
            self.speed_lines.update(dt, 0.0)  # get rid of the effect
            if self.standings:
                self.standings.update(dt)  # AI karts still finish behind the player
            for billboard in self.game.billboards:
                if not isinstance(billboard, Player):
                    billboard.update(dt)

        # after all movement, so floor and billboards use the same camera
        self.camera.update(dt)
        for billboard in self.game.billboards:
            billboard.project()
        # after project(), bolts aim at the current kart rects
        self.shrink_effects.update(dt, self.player)

        # debugging
        self.game.debug_values["phase"] = self.phase.name
        self.game.debug_values["pos"] = f"{self.player.pos.x:.3f}, {self.player.pos.y:.3f}"
        if isinstance(self.player, Player):
            self.game.debug_values["last_road_pos"] = (
                f"{self.player.last_road_pos.x:.3f}, {self.player.last_road_pos.y:.3f}")
        self.game.debug_values["lap"] = f"{self.current_lap}/{self.course.max_laps}"
        self.game.debug_values["checkpoint"] = f"{self.current_checkpoint}"


    def blit_scrolling(self, screen, image, rate, y):
        # rate 1.0 = moves with the ground, < 1.0 = farther away
        image_width = image.get_width()
        offset = int(self.camera.angle * self.game.sky_speed * rate) % image_width
        x = -offset
        while x < screen.get_width():  # tile if image is narrower than screen
            screen.blit(image, (x, y))
            x += image_width


    def get_results_scroll_offset(self, num_lines, visible_lines, line_height):
        # hold at top, scroll down, hold at bottom, jump back to top
        max_offset = (num_lines - visible_lines) * line_height
        if max_offset <= 0:
            return 0
        delay = self.game.config["Hud.finish_scroll_delay"]
        speed = self.game.config["Hud.finish_scroll_speed"]
        cycle_duration = delay + max_offset / speed + delay
        time_in_cycle = self.results_scroll_time % cycle_duration
        offset = (time_in_cycle - delay) * speed
        return int(min(max(offset, 0), max_offset))
    

    def draw(self, screen):
        self.blit_scrolling(screen, self.game.background, self.game.config["Visuals.sky_scroll_rate"], self.game.background_y)
        self.blit_scrolling(screen, self.game.mountains, self.game.config["Visuals.mountain_scroll_rate"], self.game.mountains_y)
        self.map.draw(screen)
        # world sprites far to near, then screen sprites (traffic light, particles)
        billboards = sorted(self.game.billboards, key=lambda b: b.depth, reverse=True)
        # shadows lie on the floor, so they go below every billboard
        for billboard in billboards:
            billboard.draw_shadow(screen)
        for billboard in billboards:
            billboard.draw(screen)
            
        # draw particles seperately with draw order (closer = drawn later)
        particles = [sprite for sprite in self.game.all_sprites if isinstance(sprite, Particle)]
        for particle in sorted(particles, key=lambda particle: particle.pos.y):
            particle.draw(screen)

        for sprite in self.game.all_sprites:
            if not isinstance(sprite, Particle):
                sprite.draw(screen)

        self.speed_lines.draw(screen)
        self.shrink_effects.draw(screen)

        if self.phase in [RacePhase.COUNTDOWN, RacePhase.RACING]:
            self.hud.draw(screen)

        elif self.phase == RacePhase.FINISHED and self.game.scene_stack[-1] is self:
            shade = pg.Surface(screen.get_size(), pg.SRCALPHA)
            shade.fill((0, 0, 0, 140))
            screen.blit(shade, (0, 0))

            center_x = screen.get_width() // 2
            line_height = 12
            self.draw_text(screen, "FINISH!", (center_x, 40), "yellow")

            # no standings in time trial (or on courses without AI path) -> lap list
            if self.standings:
                bottom = self.draw_standings_results(screen, 52)
            else:
                bottom = self.draw_lap_results(screen, 52)

            self.draw_text(screen, "Enter: continue", (center_x, bottom + line_height))


    def draw_standings_results(self, screen, top):
        # one row per kart: position, icon, total time, gap to the winner
        row_height = 19
        column_gap = 4
        icons = self.game.assets["spritesheets"]["kart_icons"]
        icon_width = icons[0].get_width()
        position_width = self.game.font.size("0.")[0]
        time_width = self.game.font.size("00:00.00")[0]
        gap_width = self.game.font.size("+00:00.00")[0]
        row_width = position_width + icon_width + time_width + gap_width + 3 * column_gap

        position_x = (screen.get_width() - row_width) // 2
        icon_x = position_x + position_width + column_gap
        time_x = icon_x + icon_width + column_gap
        gap_x = time_x + time_width + column_gap

        finish_times = self.standings.finish_times
        winner_time = finish_times[self.standings.finish_order[0]]  # player has finished

        y = top
        for position, kart in enumerate(self.standings.ranking(), start=1):
            center_y = y + row_height // 2
            color = "yellow" if kart is self.player else "white"
            self.draw_text(screen, f"{position}.", (position_x, center_y), color, anchor="midleft")
            icon = icons[int(kart.name.removeprefix("kart")) - 1]
            screen.blit(icon, icon.get_rect(midleft=(icon_x, center_y)))

            finish_time = finish_times.get(kart)
            if finish_time is None:  # still racing
                self.draw_text(screen, "--:--.--", (time_x, center_y), "gray60", anchor="midleft")
            else:
                self.draw_text(screen, HUD.format_time(finish_time), (time_x, center_y),
                               color, anchor="midleft")
                if position > 1:
                    gap_text = f"+{HUD.format_time(finish_time - winner_time)}"
                    self.draw_text(screen, gap_text, (gap_x, center_y), color, anchor="midleft")
            y += row_height
        return y


    def draw_lap_results(self, screen, top):
        center_x = screen.get_width() // 2
        line_height = 12

        # time trial: check if you beat the current record
        record_types = []
        if self.new_race_record:
            record_types.append("COURSE")
        if self.new_lap_record:
            record_types.append("LAP")
        if record_types:
            new_record_line = f"NEW {' & '.join(record_types)} RECORD!"
            self.draw_text(screen, new_record_line, (center_x, top), "red")

        total_line = f"Total {HUD.format_time(self.race_time)}"
        lap_lines = [f"Lap {lap} {HUD.format_time(t)}" for lap, t in enumerate(self.lap_times, start=1)]
        star_image = self.game.assets["sprites"]["star"]
        text_width = max(self.game.font.size(line)[0] for line in [total_line] + lap_lines)
        text_x = center_x - text_width // 2

        y = top + line_height + 1
        self.draw_text(screen, total_line, (text_x, y), anchor="midleft")
        box_margin_top = 3
        y += line_height + box_margin_top

        # scrolling lap list box, only a few laps visible at a time
        visible_laps = self.game.config["Hud.finish_visible_laps"]
        box_padding_top = 1
        box_padding_bottom = 1
        box_rect = pg.Rect(0, 0,
                           text_width + star_image.get_width() + 2 + box_padding_top * 2,
                           min(len(lap_lines), visible_laps) * line_height + box_padding_top + box_padding_bottom)
        box_rect.midtop = (center_x + (star_image.get_width() + 2) // 2, y - line_height // 2 - box_padding_top)
        scroll_offset = self.get_results_scroll_offset(len(lap_lines), visible_laps, line_height)
        previous_clip = screen.get_clip()
        screen.set_clip(box_rect)

        fastest_lap_index = self.lap_times.index(min(self.lap_times))
        lap_y = y - scroll_offset
        for index, line in enumerate(lap_lines):
            color = "gold" if index == fastest_lap_index else "white"
            line_rect = self.draw_text(screen, line, (text_x, lap_y), color, anchor="midleft")
            if index == fastest_lap_index:
                star_rect = star_image.get_rect(midleft=(line_rect.right + 2, line_rect.centery))
                screen.blit(star_image, star_rect)
            lap_y += line_height

        screen.set_clip(previous_clip)
        return box_rect.bottom
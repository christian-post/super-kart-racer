from math import pi
from pathlib import Path
import pygame as pg

from src.scenes import SCENES
from src.config import Config
from src.game_mode import GameMode
from src.records import Records

vec = pg.math.Vector2


class Game:
    def __init__(self):
        pg.init()

        # sound settings
        pg.mixer.set_reserved(1)
        self.engine_channel = pg.mixer.Channel(0)  # engine sound

        # specify the directories for asset loading
        # TODO create a Loader scene
        base_dir = Path(__file__).parents[0]
        self.assets_folder = Path(base_dir, "..", "assets")

        # settings.toml (user, created from example) + config.toml (constants), both accessed via self.config
        self.config = Config(
            Path(base_dir, "..", "settings.toml"),
            Path(base_dir, "..", "settings.example.toml"),
            Path(base_dir, "..", "config.toml"))

        # time trial records
        self.records = Records(Path(base_dir, "..", "records.dat"))

        # debugging
        self.debug_font = pg.font.SysFont('consolas', self.config["Debug.font_size"])
        self.show_debug = False
        self.debug_values = {}

        # game variables
        self.clock = pg.time.Clock()
        self.display_screen = pg.display.set_mode(
            (self.config["Video.display_w"], self.config["Video.display_h"])
            )
        self.display_rect = self.display_screen.get_rect()
        self.game_screen = pg.Surface(
            (self.config["Video.game_screen_w"], self.config["Video.game_screen_h"])
            )
        self.game_screen_rect = self.game_screen.get_rect()

        self.assets = {
            "sprites": {},
            "spritesheets": {},
            "backgrounds": {},
            "portraits": {},
            "fonts": {},
            "sounds": {},
            "pitched_sounds": {},
            "music": {},
        }  # gets populated by the AssetLoader scene
        # courses (tmx data) get loaded individually before each race

        # TODO make background scenery course-specific (via TMX data)

        # px per radian so the sky moves at the same rate as the ground (90 deg FOV)
        self.sky_speed = self.game_screen.get_width() / (pi / 2)

        self.all_sprites = pg.sprite.Group()  # TODO rename?
        self.billboards = pg.sprite.Group()  # sprites that are drawn relative to the Mode7 map and scaled up/down relative to the camera distance

        self.font = pg.font.Font(Path(self.assets_folder, "fonts", "PressStart2P.ttf"), 8)  # menu text

        # race objects, set by the Race scene (sprites access them through game)
        self.player = None
        self.camera = None
        self.course = None
        self.map = None
        self.shrink_effects = None
        self.started = False  # if the race has started (starts after green light)
        self.mode = GameMode.SINGLE_RACE  # set by the ModeSelect scene
        self.grand_prix = None  # set by KartSelect scene in grand prix mode
        self.standings = None

        # scene stack: top scene gets events/updates,
        # transparent scenes also draw the scene below them
        self.scene_stack = []
        self.push_scene("AssetLoader")

        # game loop active flag
        self.running = True

    # --- scene management ---

    def push_scene(self, name, **kwargs):
        scene = SCENES[name](self, **kwargs)
        self.scene_stack.append(scene)
        scene.startup()


    def pop_scene(self):
        self.scene_stack.pop().cleanup()
        if not self.scene_stack:
            self.running = False


    def switch_scene(self, name, **kwargs):
        # replace the whole stack with a new scene
        while self.scene_stack:
            self.scene_stack.pop().cleanup()
        self.debug_values.clear()
        self.push_scene(name, **kwargs)


    def ground_speed_at(self, pos):
        return self.course.ground_speed_at(pos) if self.course else 1.0


    def check_in_killzone(self, pos):
        return self.course.in_killzone(pos) if self.course else False


    # --- audio ---

    def play_music(self, name, loops=-1, fade_ms=500):
        pg.mixer.music.load(self.assets["music"][name])
        pg.mixer.music.set_volume(self.config["Audio.music_volume"])
        pg.mixer.music.play(loops, fade_ms=fade_ms)


    def stop_music(self, fade_ms=500):
        pg.mixer.music.fadeout(fade_ms)


    def play_sfx(self, name, loops=0, pitch_index=None, channel=None):
        # pitch_index selects a pre-computed pitch level, channel forces a specific channel
        if pitch_index is None:
            sound = self.assets["sounds"][name]
        else:
            sound = self.assets["pitched_sounds"][name][pitch_index]

        if channel is None:
            channel = sound.play(loops)
        else:
            channel.play(sound, loops)

        # channel volume is reset on play, so set it afterwards
        if channel is not None:
            channel.set_volume(self.config["Audio.sfx_volume"])
        return channel

    
    def events(self):
        for event in pg.event.get():
            if event.type == pg.QUIT:
                self.running = False

            if event.type == pg.KEYDOWN:
                if event.key == pg.K_F1:
                    self.show_debug = not self.show_debug
                elif event.key == pg.K_F12:
                    self.take_screenshot()

            # builtin and custom events go to the active scene
            if self.scene_stack:
                self.scene_stack[-1].get_event(event)


    def update(self, dt):
        if self.scene_stack:
            self.scene_stack[-1].update(dt)


    def draw_debug(self):
        line_y = 5
        for name, value in self.debug_values.items():
            if isinstance(value, float):
                value = f'{value:.4f}'
            text = self.debug_font.render(f'{name}: {value}', True,
                                        pg.Color('white'), pg.Color('black'))
            self.display_screen.blit(text, (5, line_y))
            line_y += text.get_height()


    def take_screenshot(self):
        surf = self.display_screen.copy()
        directory = Path(__file__).parents[0] / ".." / "screenshots"
        next_index = len(list(directory.glob("*.png")))
        pg.image.save(surf, Path(directory, f"screenshot_{next_index:03d}.png"))
        

    def draw(self):
        # find the lowest visible scene, then draw upwards
        first_visible = len(self.scene_stack) - 1
        while first_visible > 0 and self.scene_stack[first_visible].transparent:
            first_visible -= 1
        for scene in self.scene_stack[first_visible:]:
            scene.draw(self.game_screen)

        # scale up the game screen to the display
        transformed_screen = pg.transform.scale(self.game_screen, self.display_rect.size)
        self.display_screen.blit(transformed_screen, (0, 0))

        if self.show_debug:
            self.draw_debug()

        pg.display.update()
        
        
    def run(self):
        self.running = True
        while self.running:
            delta_time = self.clock.tick(self.config["Video.fps"]) / 1000
            pg.display.set_caption(f"FPS: {round(self.clock.get_fps(), 2)}")
            self.events()        
            self.update(delta_time)
            self.draw()

        self.config.save()
        pg.quit()
        
        
        

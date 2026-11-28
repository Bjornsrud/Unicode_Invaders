"""
Unicode Invaders
Bjornsrud, 2026

A little Space Invaders clone, using only the Python standard library.
"""

import tkinter as tk
import json
from pathlib import Path
import random
import sys
import io
import wave
import struct
import shutil
import subprocess
from threading import Thread, Lock
from time import monotonic

# Setup Canvas
W, H = 640, 480
SCALE = 1.25 # = 800x600
EXTRA_LIFE = 1000
FIRE_INTERVAL = 0.5
ATTRACT_INTERVAL = 7
SCORE_COUNT = 10
SCORE_FILE = Path(__file__).resolve().with_name("unicode_invaders_scores.json")

# Load or initialise the high score table
def load_scores():
    defaults = [("AAA", n*500, 0, False) for n in range(SCORE_COUNT, 0, -1)]
    try:
        rows = json.loads(SCORE_FILE.read_text(encoding="utf-8"))
        if len(rows) != SCORE_COUNT or not all(
            isinstance(r, list) and len(r) == 4 and
            isinstance(r[0], str) and len(r[0]) == 3 and
            r[0].isascii() and r[0].isalpha() and
            type(r[1]) is int and r[1] >= 0 and
            type(r[2]) is int and r[2] >= 0 and type(r[3]) is bool
            for r in rows):
            return defaults
        return sorted(rows, key=lambda r: r[1], reverse=True)
    except (OSError, ValueError, TypeError):
        return defaults

high_scores = load_scores()
cheated = False
entering_initials = False
initials = ""
score_checked = False
attract_scores = False
attract_deadline = 0
save_failed = False

root = tk.Tk()
root.title("Unicode Invaders")
root.resizable(False, False)
c = tk.Canvas(root, width=int(W*SCALE), height=int(H*SCALE),
bg="black", highlightthickness=0)
c.pack()

# Centre the window on the screen on startup
root.update_idletasks()
width, height = int(W*SCALE), int(H*SCALE)
x = (root.winfo_screenwidth() - width) // 2
y = (root.winfo_screenheight() - height) // 2
root.geometry(f"{width}x{height}+{x}+{y}")

# Generate a pixel-art window icon
icon = tk.PhotoImage(width=32, height=32)
invader_icon = (
    "00100000100",
    "00010001000",
    "00111111100",
    "01101110110",
    "11111111111",
    "10111111101",
    "10100000101",
    "00011011000",
)

for y, row in enumerate(invader_icon):
    for x, pixel in enumerate(row):
        if pixel == "1":
            icon.put("indigo", to=(5+x*2, 8+y*2, 7+x*2, 10+y*2))

root.iconphoto(True, icon)

keys = set()
splash, paused = True, False
shields = {}
sound_enabled = True
sound_lock = Lock()

# Synthesise sound effects as WAV data in memory
def make_sound(duration, sample):
    rate = 22050
    count = int(rate * duration)
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes(b"".join(
            struct.pack("<h", int(16000 * sample(i/rate, i/count)))
            for i in range(count)))
    return data.getvalue()

def noise(t, p):
    return random.uniform(-1, 1) * (
        0.6+0.4*(1 if t*45 % 1 < 0.5 else -1)) * (1-p)**2

laser = make_sound(0.09, lambda t, p:
    (1 if (1800*t-8000*t*t) % 1 < 0.5 else -1) * (1-p))

explosion = make_sound(0.4, noise)
death = make_sound(0.8, noise)

# Initialise platform-specific audio playback
audio_player = None
mac_sounds = {}

if sys.platform == "win32":
    import winsound

elif sys.platform == "darwin":
    import ctypes as ct

    try:
        appkit = ct.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
        objc = ct.CDLL("/usr/lib/libobjc.A.dylib")

        for func in (objc.objc_getClass, objc.sel_registerName):
            func.argtypes = [ct.c_char_p]
            func.restype = ct.c_void_p

        def msg(obj, selector, result, types=(), args=()):
            method = ct.CFUNCTYPE(result, ct.c_void_p,
                                  ct.c_void_p, *types)(("objc_msgSend", objc))
            return method(obj, objc.sel_registerName(selector), *args)

        for sound in (laser, explosion, death):
            data = msg(objc.objc_getClass(b"NSData"), b"alloc", ct.c_void_p)
            data = msg(data, b"initWithBytes:length:", ct.c_void_p,
                       (ct.c_char_p, ct.c_size_t), (sound, len(sound)))
            native = msg(objc.objc_getClass(b"NSSound"), b"alloc", ct.c_void_p)
            native = msg(native, b"initWithData:", ct.c_void_p,
                         (ct.c_void_p,), (data,))
            msg(data, b"release", None)
            if native:
                mac_sounds[sound] = native
    except (OSError, AttributeError):
        pass

else:
    audio_player = next(
        filter(None, map(shutil.which, ("paplay", "pw-play", "aplay"))), None)

# Play sound without blocking or queuing
def play_sound(data):
    if not sound_enabled:
        return

    if sys.platform == "darwin":
        if native := mac_sounds.get(data):
            msg(native, b"stop", None)
            msg(native, b"play", ct.c_bool)
        return

    if sys.platform != "win32" and not audio_player:
        return

    if not sound_lock.acquire(blocking=False):
        return

    def playback():
        try:
            if sys.platform == "win32":
                winsound.PlaySound(data, winsound.SND_MEMORY)
            elif audio_player:
                subprocess.run([audio_player], input=data,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, RuntimeError):
            pass
        finally:
            sound_lock.release()

    Thread(target=playback, daemon=True).start()

# Handle input and game state transitions
def key_down(e):
    global splash, paused, sound_enabled, score, lives, cheated, initials
    key = e.keysym

    if key in keys:
        return
    keys.add(key)

    if entering_initials:
        if key == "BackSpace":
            initials = initials[:-1]
        elif key == "Return" and len(initials) == 3:
            submit_score()
        elif len(initials) < 3 and len(e.char) == 1 and e.char.isascii() and e.char.isalpha():
            initials += e.char.upper()
        return

    if key.lower() == "s":
        sound_enabled = not sound_enabled
    elif splash:
        splash = False
        reset()
    elif key.lower() == "a" and lives > 0:
        lives += 1
        score = 0
        cheated = True
        c.delete("cheat_notice")
        temporary(W/2, 45, "CHEATER!", "red", 18, 1500, "cheat_notice")
    elif key == "space" and lives > 0:
        paused = not paused
    elif key in ("Control_L", "Control_R"):
        fire()

root.bind("<KeyPress>", key_down)
root.bind("<KeyRelease>", lambda e: keys.discard(e.keysym))
root.bind("<FocusOut>", lambda e: keys.clear())

# Scaled canvas utilities
def sprite(x, y, char, color, size=20, tags=()):
    return c.create_text(x*SCALE, y*SCALE, text=char, fill=color,
                         font=("Consolas", round(size*SCALE)), tags=tags)

def coords(item):
    return [v/SCALE for v in c.coords(item)]

def move(item, dx, dy):
    c.move(item, dx*SCALE, dy*SCALE)

def position(item, x, y):
    c.coords(item, x*SCALE, y*SCALE)

# Sprite and collision utilities
def collision(x, y, targets):
    for target in targets:
        u, v = targets[target] if isinstance(targets, dict) else coords(target)
        if abs(x-u) < 15 and abs(y-v) < 15:
            return target
    return None

def temporary(x, y, char, color, size, duration, tags=()):
    item = sprite(x, y, char, color, size, tags)
    root.after(duration, lambda: c.delete(item))

def explode(item):
    temporary(*coords(item), "💥", "orange", 26, 200)
    play_sound(death if item == player else explosion)

def remove(item, group):
    group.remove(item)
    c.delete(item)

# Award points and extra lives at score milestones
def award(points):
    global score, lives
    lives += (score+points) // EXTRA_LIFE - score // EXTRA_LIFE
    score += points

# Enforce weapon cooldown
def fire():
    global last_shot
    now = monotonic()
    if lives > 0 and not respawn and not paused and now-last_shot >= FIRE_INTERVAL:
        x, y = coords(player)
        shots.append(sprite(x, y-18, "│", "yellow"))
        last_shot = now
        play_sound(laser)

# Rebuild destructible shields
def reset_shields():
    global shields
    c.delete("shield")
    shields = {sprite(x, y, "■", "green", 14, "shield"): (x, y)
               for base in (80, 220, 360, 500)
               for i in range(6) for j in range(3)
               for x, y in [(base+i*12, H-102+j*12)]}

# Generate a new alien formation and restore shields
def spawn_wave():
    global aliens, direction
    aliens = [sprite(80+x*45, 85+y*35, "👾",
                     ("violet", "cyan", "lime")[y%3], 20, "alien")
              for y in range(4) for x in range(10)]
    direction = 1
    reset_shields()

hud_state = overlay_state = None

def clear_screen():
    global hud_state, overlay_state
    c.delete("all")
    hud_state = overlay_state = None

def refresh_hud():
    global hud_state
    state = score, lives, level, sound_enabled
    if state != hud_state:
        c.delete("status")
        sprite(W/2, 18, f"SCORE {score:05}   LIVES {lives}   WAVE {level}",
               "white", 14, "status")
        sprite(W/2, H-8, "SOUND ON" if sound_enabled else "SOUND OFF",
               "gray", 7, "status")
        hud_state = state

def refresh_overlay(state):
    global overlay_state
    if state == overlay_state:
        return False
    c.delete("hud")
    overlay_state = state
    return True

# Initialise a new game
def reset():
    global player, shots, bombs, ufos, score, lives, level
    global respawn, ufo_direction, ufo_timer, last_shot, paused
    global cheated, score_checked, entering_initials, initials
    cheated, score_checked, entering_initials, initials = False, False, False, ""
    clear_screen()
    c.config(bg="black")
    score, lives, level, respawn = 0, 3, 1, 0
    paused = False
    player = sprite(W/2, H-30, "▲", "white", 26)
    shots, bombs, ufos = [], [], []
    last_shot = float("-inf")
    ufo_direction = 1
    ufo_timer = random.randint(400, 900)
    spawn_wave()

# Prepare an attract screen
def prepare_attract(show_scores):
    global score, lives, level, attract_scores, attract_deadline
    clear_screen()
    c.config(bg="black")
    score, lives, level = 0, 0, 0
    attract_scores = show_scores
    attract_deadline = monotonic() + ATTRACT_INTERVAL

# Display the title screen and gameplay instructions
def show_splash():
    global splash_prompt
    prepare_attract(False)

    sprite(W/2, 85, "*** Unicode Invaders ***", "yellow", 24)
    sprite(W/2, 122, "by Bjornsrud", "violet", 16)
    sprite(W/2, 167, "Arrow keys to move", "white", 15)
    sprite(W/2, 197, "Ctrl to shoot", "yellow", 15)
    sprite(W/2, 227, "Space to pause", "cyan", 15)
    sprite(W/2, 257, "S to toggle sound", "magenta", 15)
    sprite(W/2, 295, f"Extra life for every {EXTRA_LIFE} points", "lime", 14)
    splash_prompt = sprite(W/2, 335, "Press any key to start", "orange", 16)
    reset_shields()

# Display the high score table
def show_high_scores():
    global splash_prompt
    prepare_attract(True)
    sprite(W/2, 60, "* High Scores *", "yellow", 24)
    columns = (W/2-120, W/2, W/2+120, W/2+230)
    for x, heading in zip(columns, ("INITIALS", "SCORE", "WAVE")):
        sprite(x, 100, heading, "cyan", 14)
    for i, (name, points, reached, used_cheat) in enumerate(high_scores):
        y = 130+i*25
        for x, value in zip(columns[:3], (name, f"{points:05}", str(reached))):
            sprite(x, y, value, "white", 16)
        if used_cheat:
            sprite(columns[3], y, "CHEATER!", "red", 14)
    splash_prompt = sprite(W/2, 414, "Press any key to start", "orange", 16)
    if save_failed:
        sprite(W/2, 445, "High scores could not be saved", "gray", 10)

# Record a qualifying score once per game
def check_high_score():
    global score_checked, entering_initials, initials
    score_checked = True
    if score > high_scores[-1][1]:
        entering_initials = True
        initials = ""
        keys.clear()

# Insert the score and return to attract mode
def submit_score():
    global entering_initials, splash, save_failed
    high_scores.append((initials, score, level, cheated))
    high_scores.sort(key=lambda r: r[1], reverse=True)
    del high_scores[SCORE_COUNT:]
    try:
        SCORE_FILE.write_text(json.dumps(high_scores, indent=2), encoding="utf-8")
        save_failed = False
    except OSError:
        save_failed = True
    entering_initials = False
    splash = True
    keys.clear()
    show_high_scores()

# Occasionally send a bonus UFO across the screen
def update_ufo():
    global ufo_timer, ufo_direction
    if not ufos:
        ufo_timer -= 1
        if ufo_timer <= 0:
            ufo_direction = random.choice((-1, 1))
            x = -20 if ufo_direction == 1 else W+20
            ufos.append(sprite(x, 45, "🛸", "magenta", 24))
            ufo_timer = random.randint(400, 900)
    else:
        u = ufos[0]
        move(u, ufo_direction*3, 0)
        if not -30 < coords(u)[0] < W+30:
            remove(u, ufos)

def return_to_menu():
    global splash
    splash = True
    keys.clear()
    show_high_scores()

# Main game loop
def game():
    global direction, lives, level, respawn
    root.after(20, game)
    blink = int(monotonic()*2) % 2

    # Alternate title and high score screens
    if splash:
        if monotonic() >= attract_deadline:
            (show_splash if attract_scores else show_high_scores)()
        refresh_hud()
        c.itemconfig(splash_prompt, state="normal" if blink else "hidden")
        return

    refresh_hud()

    # Suspend gameplay while paused
    if paused:
        if refresh_overlay(("paused", blink)) and blink:
            sprite(W/2, H/2, "PAUSED", "yellow", 28, "hud")
        return

    # Freeze movement and flash the screen after a player hit
    if respawn:
        refresh_overlay(None)
        respawn -= 1
        c.config(bg="darkred" if respawn // 5 % 2 else "black")
        if not respawn:
            position(player, W/2, H-30)
            if lives > 0:
                c.itemconfig(player, state="normal")
            for b in bombs[:]:
                remove(b, bombs)
        return

    # Handle game over and restarting
    if lives <= 0:
        if not score_checked:
            check_high_score()
        if entering_initials:
            if refresh_overlay(("initials", initials)):
                c.create_rectangle(100*SCALE, 150*SCALE, 540*SCALE, 330*SCALE,
                                   fill="black", outline="yellow", tags="hud")
                sprite(W/2, 180, "NEW HIGH SCORE!", "yellow", 24, "hud")
                sprite(W/2, 220, "Enter your initials", "white", 16, "hud")
                sprite(W/2, 260, " ".join(initials.ljust(3, "_")), "cyan", 28, "hud")
                sprite(W/2, 305, "Press Enter to confirm", "white", 12, "hud")
            return
        if refresh_overlay(("game_over", blink)):
            if blink:
                sprite(W/2, H/2-50, "GAME OVER", "red", 28, "hud")
            sprite(W/2, H/2-10, "Press R to restart or Enter for menu", "white", 14, "hud")
        if "r" in keys:
            reset()
        elif "Return" in keys:
            return_to_menu()
        return

    refresh_overlay(None)

    # Move the player and handle continuous fire
    x, y = coords(player)
    dx = 5 * (("Right" in keys) - ("Left" in keys))
    if dx:
        move(player, max(20, min(W-20, x+dx))-x, 0)

    if keys & {"Control_L", "Control_R"}:
        fire()

    # Advance to the next level when all aliens are destroyed
    if not aliens:
        level += 1
        spawn_wave()

    update_ufo()

    # Accelerate and move the alien formation
    speed = min(8, 0.75 + (level-1)*0.14 + (40-len(aliens))*0.04)
    if any(not 20 < coords(a)[0]+direction*speed < W-20 for a in aliens):
        direction *= -1
        move("alien", 0, 18)
    move("alien", direction*speed, 0)

    # Destroy shields on contact and check invasion
    for a in aliens:
        x, y = coords(a)
        if y > H-117:
            for s, (u, v) in list(shields.items()):
                if abs(x-u) < 15 and abs(y-v) < 15:
                    del shields[s]
                    c.delete(s)
        if y > H-50:
            lives = 0

    if lives <= 0:
        return

    # Random enemy fire, increasing with level
    if random.random() < min(0.12, 0.02+level*0.008):
        bombs.append(sprite(*coords(random.choice(aliens)), "│", "red"))

    # Move projectiles and check collisions
    for group, dy in ((shots, -9), (bombs, 4)):
        for b in group[:]:
            move(b, 0, dy)
            x, y = coords(b)
            if not 0 < y < H:
                remove(b, group)
                continue

            # Both friendly and enemy fire can damage shields
            if s := collision(x, y, shields):
                del shields[s]
                c.delete(s)
                remove(b, group)
                continue

            # Check other targets only if no shield was hit
            targets = aliens + ufos if group is shots else [player]
            if not (a := collision(x, y, targets)):
                continue

            remove(b, group)
            explode(a)

            # Stop processing collisions after a player hit
            if a == player:
                lives -= 1
                respawn = 40
                c.itemconfig(player, state="hidden")
                return

            # Award points and display UFO bonuses
            if a in ufos:
                points = random.choice((100, 150, 300))
                temporary(*coords(a), str(points), "yellow", 14, 800)
                remove(a, ufos)
                award(points)
            else:
                remove(a, aliens)
                award(10)

# Start application
show_splash()
game()
root.mainloop()

# Wallpaper RGB Sync

Makes a SteelSeries keyboard glow with the main colors of your screen: your Wallpaper Engine wallpaper, a game, a video, or whatever app is open.

- **Follows your whole screen**, live wallpapers included.
- **Uses only the main and secondary colors**, so small details don't clutter the keyboard.
- **Ignores desktop icons** when your desktop is showing.
- **Fades smoothly**, and moves quickly when the scene really changes.
- **Keeps going** if SteelSeries GG restarts or slows down.
- **Lights a Legion S7 Gen 7 laptop's own keyboard too**, if you have one.

It's a separate program, not a Wallpaper Engine plugin, and it works without Wallpaper Engine too.

## What you need

- Windows 11, or Windows 10 version 2004 or later
- [SteelSeries GG](https://steelseries.com/gg), installed and running
- [Python 3](https://www.python.org/downloads/) (tick **Add python.exe to PATH** when installing)
- A SteelSeries keyboard with RGB lighting

Built and used on an **Apex Pro TKL Wireless** with Windows 11 and Python 3.11. Other keyboards should work with the options below, but haven't been tested.

## Install

1. On this page, click **Code > Download ZIP** and unzip it.
2. Open the unzipped folder, right-click an empty spot, and choose **Open in Terminal**.
3. Run:

   ```powershell
   python -m pip install -r requirements.txt
   ```

## Use

1. Make sure SteelSeries GG is running.
2. Double-click **Start Wallpaper RGB Sync.bat**.
3. Leave the window open while you use it. You can minimize it.

To stop, close the window or press Ctrl+C. The keyboard goes back to its normal lighting. Starting it again replaces the copy that's already running.

**Desktop shortcut:** right-click the `.bat` file, then **Show more options > Send to > Desktop (create shortcut)**.

**Start with Windows:** press Win+R, enter `shell:startup`, and put a shortcut to the `.bat` file in that folder.

## Set it up for your keyboard

The default is a TKL keyboard with per-key lighting.

| Keyboard | Add this option |
|---|---|
| TKL, per-key lighting | none |
| Full size with numpad, per-key lighting | `--columns 22` |
| Zoned lighting, such as the Apex 3 | `--keyboard zoned` |

To add options, right-click the `.bat` file, choose **Edit**, and put them before the `%*`:

```bat
python wallpaper_rgb_sync.py --columns 22 --fade 1 %*
```

## Laptop keyboard

The built-in per-key keyboard of the **Lenovo Legion S7 Gen 7** (tested on the 16IAH7) is found and lit automatically, with the same colors. Other laptops aren't supported.

| Option | What it does |
|---|---|
| `--laptop auto` | Lights the laptop too, if it's supported (default) |
| `--laptop off` | Leaves the laptop keyboard alone |
| `--laptop only` | Lights just the laptop; SteelSeries GG isn't needed |

It uses the keyboard's temporary live mode, so your saved lighting profiles aren't changed, and they come back when you close the program.

## Adjust the look

| Option | Default | What it does |
|---|---|---|
| `--colors` | 2 | How many main colors to use |
| `--saturation` | 1.25 | Color strength; 1 is true to the screen |
| `--brightness` | 1.2 | Lifts darker parts; 1 leaves them as they are |
| `--fade` | 0.6 | Seconds to fade to a new color |
| `--settle` | 0.4 | Seconds of screen averaged together; higher is calmer |
| `--blend` | 1.1 | How softly colors run into each other; 0 is sharp |
| `--white-balance R G B` | 1 1 1 | Corrects the LEDs, for example `1 0.85 0.8` if whites look blue |
| `--source wallpaper` | screen | Follows only the wallpaper, never apps |
| `--style mosaic` | palette | Shows a tiny picture of the screen instead of the main colors |
| `--monitor` | 1 | Which monitor to follow |
| `--mirror` | off | Flips left and right |

To see every option, run `python wallpaper_rgb_sync.py --help`.

## If something's wrong

- **"Can't reach SteelSeries GG yet":** start GG. The program connects by itself.
- **Nothing lights up:** in GG, look under **Engine > Apps** and check that **Wallpaper RGB Sync** is turned on.
- **"python is not recognized":** reinstall Python with **Add python.exe to PATH** ticked.
- **Colors freeze during games:** Wallpaper Engine may be pausing the wallpaper. This only matters with `--source wallpaper`.
- **Pale or pastel wallpapers look almost white:** this is a known weak spot, because LEDs wash out pale colors. Try `--saturation 2`.
- **Laptop keyboard stuck on one color:** this can happen if the program was force-closed. Start it again, then close its window normally.
- **Laptop keyboard stays dark:** its brightness may be turned all the way down. Turn it up the way you normally do.
- **Anything else:** check `wallpaper_rgb_sync.log`, next to the script.

## How it works

It takes about 15 screenshots a second, shrinks them, leaves out the desktop icons, and finds the main colors in OKLab, a color space modeled on human vision. It then fades the keys toward those colors through GameSense, the local interface built into SteelSeries GG.

The Legion laptop keyboard is controlled directly over USB HID, using commands worked out by [OpenRGB](https://gitlab.com/CalcProgrammer1/OpenRGB) and [Lenovo Legion Toolkit](https://github.com/BartoszCichecki/LenovoLegionToolkit).

Screenshots stay in memory. They are never saved, and nothing is sent off your PC.

---

This is an unofficial project, not affiliated with SteelSeries, Lenovo or Wallpaper Engine.

# mural/cli.py
# GPL v3 — see LICENSE

"""mural-cli — command-line interface for the Mural Core D-Bus service."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _get_proxy():
    """Return a dasbus proxy for com.mural.Core, or exit with an error."""
    try:
        from dasbus.connection import SessionMessageBus
        bus = SessionMessageBus()
        return bus.get_proxy("com.mural.Core", "/com/mural/Core")
    except Exception as exc:
        print(f"Mural's helper (mural-core.service) doesn't answer: {exc}", file=sys.stderr)
        print("Start it with: systemctl --user start mural-core.service", file=sys.stderr)
        sys.exit(1)


def cmd_set(args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    ok = bool(proxy.SetWallpaper(args.monitor, args.path, args.scaling))
    if ok:
        print(f"Applied '{args.path}' to {args.monitor}")
    else:
        print("Failed to apply wallpaper.", file=sys.stderr)
    return 0 if ok else 1


def cmd_get(args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    if args.monitor:
        wallpaper = proxy.GetCurrentWallpaper(args.monitor)
        print(wallpaper or "(none)")
    else:
        monitors = list(proxy.GetMonitors())
        for m in monitors:
            wp = proxy.GetCurrentWallpaper(m)
            print(f"{m}: {wp or '(none)'}")
    return 0


def _status(proxy) -> dict:
    return {key: value.unpack() if hasattr(value, "unpack") else value for key, value in proxy.GetStatus().items()}


def _say_pause(proxy) -> None:
    """Whether the wallpapers move now, and if not, why."""
    from mural.core import pausing
    status = _status(proxy)
    if not status.get("paused"):
        print("Wallpaper rendering resumed.")
        return
    print(pausing.sentence(status))


def cmd_pause(_args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    proxy.SetEnabled(False)
    _say_pause(proxy)
    return 0


def cmd_resume(_args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    proxy.SetEnabled(True)
    _say_pause(proxy)
    return 0


def cmd_toggle(_args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    proxy.TogglePause()
    _say_pause(proxy)
    return 0


def _wanted(args: argparse.Namespace, on: str, now: str) -> bool:
    """Whether to turn something on, or the other way round without an argument."""
    if args.state == "toggle":
        return not bool(_get_proxy().GetStatus().get(now, False))
    return args.state == on


def cmd_stop(args: argparse.Namespace) -> int:
    stopped = _wanted(args, "now", "stopped_by_user")
    _get_proxy().SetStopped(stopped)
    print("Wallpapers stopped." if stopped else "Wallpapers started.")
    return 0


def cmd_start(_args: argparse.Namespace) -> int:
    _get_proxy().SetStopped(False)
    print("Wallpapers started.")
    return 0


def cmd_mute(args: argparse.Namespace) -> int:
    muted = _wanted(args, "on", "muted")
    _get_proxy().SetMuted(muted)
    print("Wallpapers muted." if muted else "Wallpapers have sound.")
    return 0


def cmd_icons(args: argparse.Namespace) -> int:
    hidden = _wanted(args, "hide", "icons_hidden")
    if not _get_proxy().SetIconsHidden(hidden):
        print("Failed — this needs KDE Plasma on Wayland and Mural's desktop plugin.", file=sys.stderr)
        return 1
    print("Desktop icons hidden." if hidden else "Desktop icons shown.")
    return 0


def cmd_next(_args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    ok = bool(proxy.NextWallpaper())
    if not ok:
        print("Failed — no library wallpapers found.", file=sys.stderr)
    return 0 if ok else 1


def cmd_previous(args: argparse.Namespace) -> int:
    ok = bool(_get_proxy().PreviousWallpaper(args.monitor or ""))
    if not ok:
        print("There is no earlier wallpaper.", file=sys.stderr)
    return 0 if ok else 1


def cmd_create_check(args: argparse.Namespace) -> int:
    """Say what is wrong with a wallpaper in Mural's own format. Needs no helper."""
    from mural.core import creations
    from mural.utils import creation

    path = Path(args.folder).expanduser().resolve()
    odd: list[str] = []
    if path.is_file() and path.suffix.lower() == creations.ENDING:
        try:
            made, wrong = creations.inspect(path).made, []
        except creation.CreationError as exc:
            made, wrong = None, exc.mistakes
    else:
        made, wrong, odd = creation.check(path)
    for text in wrong:
        print(f"Mistake: {text}")
    for text in odd:
        print(f"Note: {text}")
    if wrong or made is None:
        print(f"\n{path.name} can't be used yet: {len(wrong)} mistake{'s' if len(wrong) != 1 else ''}.")
        return 1
    print(f"{path.name} is fine: “{made.name}”, a {made.type}, rated {made.age_rating}.")
    return 0


def cmd_random(_args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    ok = bool(proxy.RandomWallpaper())
    if not ok:
        print("Failed — no library wallpapers found.", file=sys.stderr)
    return 0 if ok else 1


def cmd_status(_args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    from mural.core import pausing
    status = _status(proxy)
    running = bool(status.get("running", False))
    pid = int(status.get("pid", 0))
    version = str(status.get("version", "?"))
    desktop = str(status.get("desktop", "?"))
    monitors = list(status.get("monitors", []))
    print(f"Status:   {'running' if running else 'stopped'}")
    if status.get("paused"):
        print(f"          {pausing.sentence(status)}")
        if pausing.can_resume(status):
            print("          Go on with: mural-cli resume")
    print(f"PID:      {pid or '(none)'}")
    print(f"Version:  {version}")
    print(f"Desktop:  {desktop}")
    print(f"Monitors: {', '.join(monitors) or '(none)'}")
    return 0


def cmd_monitors(_args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    monitors = list(proxy.GetMonitors())
    if not monitors:
        print("(no monitors detected)")
    for m in monitors:
        wp = proxy.GetCurrentWallpaper(m)
        print(f"{m}: {wp or '(none)'}")
    return 0


def cmd_palette(args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    monitor = args.monitor
    if not monitor:
        all_mons = list(proxy.GetMonitors())
        if not all_mons:
            print("No monitors detected.", file=sys.stderr)
            return 1
        monitor = all_mons[0]
    wp = proxy.GetCurrentWallpaper(monitor)
    if not wp:
        print("No wallpaper active on monitor.", file=sys.stderr)
        return 1
    try:
        from mural.utils.palette import palette_of
        colors = palette_of(wp)
    except Exception as exc:
        print(f"Error extracting palette: {exc}", file=sys.stderr)
        return 1
    if not colors:
        print("Could not extract palette from wallpaper.")
        return 1
    for color in colors:
        print(color)
    return 0


def cmd_now_playing(_args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    raw = proxy.GetNowPlaying()
    if not raw:
        print("Nothing playing.")
        return 0
    try:
        media = json.loads(raw)
        title = media.get("title") or "Unknown"
        artist = media.get("artist") or ""
        album = media.get("album") or ""
        print(f"Title:  {title}")
        if artist:
            print(f"Artist: {artist}")
        if album:
            print(f"Album:  {album}")
    except Exception:
        print(raw)
    return 0


def cmd_login_background(args: argparse.Namespace) -> int:
    """Show the current wallpaper on the login screen, or put that back."""
    from mural.backend.discovery import find_assets_path, find_lwe_binary
    from mural.core import login_screen
    from mural.utils.tools import ToolError
    try:
        if getattr(args, "undo", False):
            print(login_screen.undo() if login_screen.can_undo() else "There is nothing to undo.")
            return 0
        screen = login_screen.detect()
        if screen.problem:
            raise ToolError(screen.problem)
        engine, assets = find_lwe_binary(), find_assets_path()
        if engine is None:
            raise ToolError("The program that draws wallpapers is missing.")
        print("Taking a picture of the wallpaper…")
        picture = login_screen.picture_of(
            _main_wallpaper(_get_proxy()), str(engine), str(assets) if assets else None, (args.width, args.height))
        login_screen.set_background(picture, screen)
    except ToolError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{screen.name} shows this wallpaper from the next login on. Undo it with: mural-cli login-background --undo")
    return 0


def _main_wallpaper(proxy) -> str:
    """The wallpaper of the first monitor."""
    from mural.utils.tools import ToolError
    monitors = list(proxy.GetMonitors())
    wallpaper = str(proxy.GetCurrentWallpaper(monitors[0])) if monitors else ""
    if not wallpaper:
        raise ToolError("No wallpaper is active." if monitors else "No monitors detected.")
    return wallpaper


def cmd_profile(args: argparse.Namespace) -> int:
    proxy = _get_proxy()
    sub = getattr(args, "profile_command", None)

    if sub == "list":
        try:
            profiles = json.loads(proxy.GetProfiles())
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if not profiles:
            print("No profiles saved.")
        for p in profiles:
            pid = p.get("id", "")
            print(f"{pid[:8]}…  {p['name']}  ({p.get('created_at', '')})")
        return 0

    if sub == "save":
        name = args.name
        try:
            profile_id = str(proxy.SaveProfile(name))
            print(f"Saved profile '{name}' (id: {profile_id[:8]}…)")
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0

    if sub == "load":
        profile_id = args.id
        try:
            ok = bool(proxy.LoadProfile(profile_id))
            if ok:
                print(f"Loaded profile {profile_id[:8]}…")
            else:
                print("Profile not found or failed to load.", file=sys.stderr)
                return 1
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0

    if sub == "delete":
        profile_id = args.id
        try:
            ok = bool(proxy.DeleteProfile(profile_id))
            if ok:
                print(f"Deleted profile {profile_id[:8]}…")
            else:
                print("Profile not found.", file=sys.stderr)
                return 1
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0

    print(f"Unknown profile subcommand: {sub}", file=sys.stderr)
    return 1


def cmd_hyprland_sync(args: argparse.Namespace) -> int:
    """One-shot Hyprland border color sync from the current primary wallpaper."""
    from mural.utils import hyprland, palette
    from mural.utils.tools import ToolError
    try:
        colours = palette.palette_of(_main_wallpaper(_get_proxy()))
        inactive = palette.pick(colours, "secondary") if args.inactive else None
        hyprland.set_borders(colours[0], inactive)
    except ToolError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Set Hyprland active border color to {colours[0]}")
    if inactive:
        print(f"Set Hyprland inactive border color to {inactive}")
    return 0


def cmd_openrgb_sync(args: argparse.Namespace) -> int:
    """One-shot OpenRGB lighting sync from the current primary wallpaper palette."""
    from mural.utils import openrgb, palette
    from mural.utils.tools import ToolError
    try:
        colour = palette.pick(palette.palette_of(_main_wallpaper(_get_proxy())), args.source)
        count = openrgb.set_color_from_hex(colour)
    except ToolError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Set {count} OpenRGB devices to {colour}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mural-cli",
        description="Control the Mural animated wallpaper platform from the terminal.",
    )
    parser.add_argument("--version", action="store_true", help="Show version and exit")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    # set
    p_set = sub.add_parser("set", help="Set wallpaper on a monitor")
    p_set.add_argument("monitor", help="Monitor name (e.g. DP-1)")
    p_set.add_argument("path", help="Path to wallpaper directory")
    p_set.add_argument(
        "--scaling", default="default",
        choices=["default", "stretch", "fit", "fill"],
        help="Scaling mode (default: default)",
    )

    # get
    p_get = sub.add_parser("get", help="Get current wallpaper on a monitor")
    p_get.add_argument("monitor", nargs="?", help="Monitor name; shows all if omitted")

    # pause / resume / toggle
    sub.add_parser("pause", help="Pause wallpaper rendering")
    sub.add_parser("resume", help="Resume wallpaper rendering")
    sub.add_parser("toggle", help="Toggle pause/resume")
    p_stop = sub.add_parser("stop", help="Close the wallpapers, which frees their memory")
    p_stop.add_argument("state", nargs="?", choices=["now", "toggle"], default="now",
                        help="toggle: start them if they are stopped")
    sub.add_parser("start", help="Show the wallpapers again after stop")
    p_mute = sub.add_parser("mute", help="Turn the sound of wallpapers off or on")
    p_mute.add_argument("state", nargs="?", choices=["toggle", "on", "off"], default="toggle")
    p_icons = sub.add_parser("icons", help="Hide or show the desktop icons (KDE Plasma)")
    p_icons.add_argument("state", nargs="?", choices=["toggle", "hide", "show"], default="toggle")
    sub.add_parser("next", help="Switch to the next wallpaper in the library")
    p_back = sub.add_parser("previous", help="Go back to the wallpaper before")
    p_back.add_argument("monitor", nargs="?", help="Monitor name; undoes the last change if omitted")
    sub.add_parser("random", help="Switch to a random wallpaper from the library")

    # status
    sub.add_parser("status", help="Show what Mural's helper is doing")

    # monitors
    sub.add_parser("monitors", help="List monitors and their current wallpapers")

    # palette
    p_pal = sub.add_parser("palette", help="Print the color palette of the active wallpaper")
    p_pal.add_argument("--monitor", help="Monitor name; uses primary if omitted")

    # now-playing
    sub.add_parser("now-playing", help="Show MPRIS now-playing info")

    # create
    p_create = sub.add_parser("create", help="For people who make wallpapers")
    create_sub = p_create.add_subparsers(dest="create_command", metavar="SUBCOMMAND", required=True)
    p_check = create_sub.add_parser("check", help="Explain mistakes in a wallpaper folder with a mural.json")
    p_check.add_argument("folder", help="The folder, or a .mural file")

    # login-background
    p_login = sub.add_parser(
        "login-background", aliases=["sddm-capture"], help="Show the current wallpaper on the login screen")
    p_login.add_argument("--undo", action="store_true", help="Put the login screen back as it was")
    p_login.add_argument("--width", type=int, default=1920, help="Width of the picture")
    p_login.add_argument("--height", type=int, default=1080, help="Height of the picture")

    # profile
    p_prof = sub.add_parser("profile", help="Manage monitor profiles")
    prof_sub = p_prof.add_subparsers(dest="profile_command", metavar="SUBCOMMAND")
    prof_sub.add_parser("list", help="List saved profiles")
    p_prof_save = prof_sub.add_parser("save", help="Save current assignments as a profile")
    p_prof_save.add_argument("name", help="Profile name")
    p_prof_load = prof_sub.add_parser("load", help="Load a saved profile")
    p_prof_load.add_argument("id", help="Profile ID (first 8 chars or full UUID)")
    p_prof_del = prof_sub.add_parser("delete", help="Delete a saved profile")
    p_prof_del.add_argument("id", help="Profile ID")

    # hyprland-sync
    p_hypr = sub.add_parser("hyprland-sync", help="One-shot Hyprland border color sync")
    p_hypr.add_argument(
        "--inactive", action="store_true",
        help="Also sync inactive border color to secondary palette color",
    )

    # openrgb-sync
    p_rgb = sub.add_parser("openrgb-sync", help="One-shot OpenRGB lighting sync")
    p_rgb.add_argument(
        "--source", default="dominant",
        choices=["dominant", "secondary", "tertiary"],
        help="Palette color to use (default: dominant)",
    )

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if getattr(args, "version", False):
        from mural import __version__
        print(f"mural-cli {__version__}")
        return

    cmd_map = {
        "set": cmd_set,
        "get": cmd_get,
        "pause": cmd_pause,
        "resume": cmd_resume,
        "toggle": cmd_toggle,
        "stop": cmd_stop,
        "start": cmd_start,
        "mute": cmd_mute,
        "icons": cmd_icons,
        "next": cmd_next,
        "previous": cmd_previous,
        "random": cmd_random,
        "create": cmd_create_check,
        "status": cmd_status,
        "monitors": cmd_monitors,
        "palette": cmd_palette,
        "now-playing": cmd_now_playing,
        "login-background": cmd_login_background,
        "sddm-capture": cmd_login_background,
        "profile": cmd_profile,
        "hyprland-sync": cmd_hyprland_sync,
        "openrgb-sync": cmd_openrgb_sync,
    }

    if not args.command:
        parser.print_help()
        return

    handler = cmd_map.get(args.command)
    if handler is None:
        print(f"Unknown command: {args.command}", file=sys.stderr)
        sys.exit(1)

    sys.exit(handler(args))


if __name__ == "__main__":
    main()

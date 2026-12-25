"""Signs in to Gmail with the browser, so that the app can read email.

Usage: uv run python scripts/sign_in.py
       uv run python scripts/sign_in.py --sign-out

The README says what to set up at Google first. The app asks only for permission to read
email. It prints no secret: if something fails, it says what, in fixed words.
"""

import sys

if __name__ == "__main__":
    # Ctrl+C can come at any time, even while something is imported. A traceback would
    # show where this folder is, so from here on there is none, in any thread. An
    # error's text could hold anything, so only its type is named.
    def show(kind, *_):
        stopped = issubclass(kind, KeyboardInterrupt)
        failed = f"It failed unexpectedly and has stopped: {kind.__name__}."
        print("Stopped." if stopped else f"{failed} Start it again.", file=sys.stderr)

    sys.excepthook = show
    sys.unraisablehook = lambda *_: None

    import threading  # only now, as Ctrl+C can come during this too

    threading.excepthook = lambda *_: None

import argparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inbox_guard.google_http import GoogleError
from inbox_guard.google_sign_in import Scope, sign_in, sign_out


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Signs in to Gmail, to read email")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument(
        "--with-settings",
        action="store_true",
        help="ask for the wider permission, which also allows reading the settings of "
        "Gmail. Use it only if Google refuses the narrow one",
    )
    choice.add_argument(
        "--sign-out",
        action="store_true",
        help="revoke the access at Google and delete it from this computer",
    )
    options = parser.parse_args(arguments)
    try:
        if options.sign_out:
            print("Signed out." if sign_out() else "You weren't signed in.")
            return 0
        print("Your browser opens now. Sign in there and allow reading email.")
        if options.with_settings:
            print("Stop with Ctrl+C.")
        else:
            print("If Google's page says that the scope is invalid, stop with Ctrl+C")
            print("and run this again with --with-settings.")
        sign_in(Scope.WITH_SETTINGS if options.with_settings else Scope.MESSAGES)
    except GoogleError as error:
        print(f"Failed: {error}")
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        if options.sign_out:
            print("You may still be signed in. Run this again.")
        else:
            print("If you had already allowed it in the browser, the sign-in may have")
            print("been saved. To remove it, run this with --sign-out.")
        return 1
    print("Signed in. The app can read email, but Google won't let it change any.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

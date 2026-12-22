"""One-time Google sign-in for the desk companion.

Run this on a computer with a browser (not the Pi):

    python -m monika.desk.auth --client-secret client_secret.json --out google_token.json

Then copy google_token.json to the Pi at /var/lib/monika/google_token.json,
owned by the monika user, mode 600. The token gives read access to Calendar
and Gmail, draft creation in Gmail, and Google Tasks.
"""

from __future__ import annotations

import argparse
import sys

from monika.desk.tools.google import SCOPES, write_private


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="monika-desk-auth")
    parser.add_argument("--client-secret", required=True, help="OAuth client JSON from Google Cloud")
    parser.add_argument("--out", default="google_token.json")
    args = parser.parse_args(argv)

    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(args.client_secret, SCOPES)
    creds = flow.run_local_server(port=0)
    write_private(args.out, creds.to_json())
    print(f"Saved {args.out} (mode 600). Copy it to /var/lib/monika/google_token.json on the Pi.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

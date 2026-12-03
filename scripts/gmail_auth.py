"""Authorize LeadPulse for the Gmail test inbox once, and write authorized.json.

Usage:
  uv run --with google-auth-oauthlib python scripts/gmail_auth.py path/to/client_secret.json

Opens a browser for the consent screen; sign in as the test inbox (leadpulse.cu@gmail.com). The
result, .leadpulse/authorized.json, is an authorized-user credential (client id and secret plus a
refresh token) that google-auth reads with Credentials.from_authorized_user_file. Keep it out of
git (it is ignored) and put it in Secret Manager.

One scope is enough for everything LeadPulse does with the inbox: gmail.modify covers reading
messages and history, users.watch, relabelling, messages.import and messages.send. It does not
allow permanently deleting mail.
"""

import argparse
from pathlib import Path

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
OUT = Path(__file__).resolve().parents[1] / ".leadpulse" / "authorized.json"


def main() -> None:
    parser = argparse.ArgumentParser(description="Write authorized.json for the Gmail test inbox")
    parser.add_argument("client_secret", type=Path, help="OAuth client JSON (Desktop app type)")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()

    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(args.client_secret), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    if not creds.refresh_token:
        raise SystemExit("No refresh token returned; remove the app's access and run again")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(creds.to_json())
    args.out.chmod(0o600)
    print("wrote", args.out)


if __name__ == "__main__":
    main()

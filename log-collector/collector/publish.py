"""Sends queued records to the Google Apps Script web app."""
import http.client
import json
import urllib.error
import urllib.request
from datetime import datetime

from .store import COLUMNS

EPOCH = datetime(1899, 12, 30)


class PublishError(Exception):
    pass


def serial(text):
    """Google Sheets date number: the same in every language and time zone setting."""
    return round((datetime.fromisoformat(text) - EPOCH).total_seconds() / 86400, 9)


def send(url, key, records, status):
    rows = [[serial(r[c]) if c == "time" else r[c] for c in COLUMNS] for r in records]
    body = json.dumps({"key": key, "rows": rows, "status": status}).encode()
    request = urllib.request.Request(url, body, {"Content-Type": "application/json"})
    try:
        # Google answers with a redirect to the page that holds the reply; urllib follows it.
        with urllib.request.urlopen(request, timeout=120) as reply:
            answer = json.loads(reply.read())
    except urllib.error.HTTPError as e:
        raise PublishError(f"Google answered with error {e.code}. Check the web app URL and its access setting.") from e
    except (OSError, http.client.HTTPException) as e:
        raise PublishError(f"Google could not be reached: {getattr(e, 'reason', None) or e!r}") from e
    except ValueError as e:
        raise PublishError('Google sent a web page instead of a reply. Deploy the script with access set to "Anyone".') from e
    if not isinstance(answer, dict) or not answer.get("ok"):
        raise PublishError(f"Google Sheet script: {answer.get('error') if isinstance(answer, dict) else answer}")

"""Reads log files through log_agent.py running on another PC."""
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

# Local network only, so an office web proxy must not be used.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class AgentSource:
    def __init__(self, url, key):
        self.url = url.rstrip("/")
        self.key = key

    def _get(self, path):
        request = urllib.request.Request(self.url + path, headers={"X-Agent-Key": self.key})
        try:
            with _opener.open(request, timeout=20) as reply:
                return reply.read()
        except urllib.error.HTTPError as e:
            raise OSError(f"Agent: {e.read(300).decode(errors='replace')}") from e
        except urllib.error.URLError as e:
            raise OSError(f"Agent not reachable at {self.url}: {e.reason}") from e
        except http.client.HTTPException as e:
            raise OSError(f"Agent connection broke off: {e!r}") from e

    def list(self):
        try:
            return [tuple(item) for item in json.loads(self._get("/files"))]
        except ValueError as e:
            raise OSError(f"{self.url} is not a log agent") from e

    def read(self, name, offset, length):
        query = urllib.parse.urlencode({"name": name, "offset": offset, "length": length})
        return self._get("/read?" + query)

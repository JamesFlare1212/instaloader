import json
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .browserpages import page_address


def request_address(url):
    parts = urlsplit(url)
    host = parts.hostname or ''
    if host.endswith(('.cdninstagram.com', '.fbcdn.net')):
        return f'{parts.scheme}://{host}/<media>'
    return page_address(url)


class RequestLog:
    def __init__(self, path):
        self.file = Path(path).open('x', encoding='utf-8', buffering=1)  # pylint: disable=consider-using-with
        self.sequence = 0

    def close(self):
        self.file.close()

    def event(self, kind, **fields):
        self.file.write(json.dumps(dict(event=kind, time_utc=datetime.now(timezone.utc).isoformat(),
                                        monotonic=time.monotonic(), **fields)) + '\n')

    def attach(self, context, scope):
        active = {}

        def begin(request):
            url = urlsplit(request.url)
            if url.scheme not in ('http', 'https'):
                return
            self.sequence += 1
            fields = dict(id=self.sequence, scope=scope, method=request.method, resource=request.resource_type,
                          url=request_address(request.url))
            active[request] = fields
            self.event('request', **fields)

        def response(reply):
            if (fields := active.get(reply.request)) is not None:
                headers = reply.headers
                self.event('response', **fields, status=reply.status, retry_after=headers.get('retry-after'),
                           date=headers.get('date'))

        def failed(request):
            if (fields := active.pop(request, None)) is not None:
                self.event('request_failed', **fields)

        context.on('request', begin)
        context.on('response', response)
        context.on('requestfailed', failed)
        context.on('requestfinished', lambda request: active.pop(request, None))

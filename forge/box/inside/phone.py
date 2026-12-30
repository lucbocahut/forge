"""The tools of an agent that tries an iPhone app: a small MCP server on standard input and output, started by the model program.

It has no key and knows no address but the gateway's. The gateway passes on nothing but these actions, and only Forge decides what is allowed.
"""
import http.client
import json
import sys

GATEWAY = ('forge-egress', 8083)
AT = {'x': {'type': 'number', 'description': 'from the left, in the last picture'}, 'y': {'type': 'number', 'description': 'from the top, in the last picture'}}
ON = {'on': {'type': 'boolean'}}
TOOLS = {
    'look': ('A picture of the screen, and the list of what is on it with names and places. Every other tool answers with the same, after it is done.', {}),
    'tap': ('Tap a place in the picture.', AT),
    'hold': ('Keep a finger on a place for a second.', AT),
    'swipe': ('Move a finger from one place to another. To scroll down, swipe up.', {**AT, 'tox': {'type': 'number'}, 'toy': {'type': 'number'}}),
    'type': ('Type on the keyboard, up to 500 characters. Tap a field first. A line break is the return key.', {'text': {'type': 'string'}}),
    'erase': ('Delete 60 characters before the cursor.', {}),
    'back': ('Go back with a swipe from the left edge.', {}),
    'restart': ('End the app and start it again.', {}),
    'dark': ('Switch to dark mode. It stays on until the end, so look at everything in light first.', {}),
    'large_text': ('Switch the largest text size on or off. The app starts again.', ON),
}


def act(name, given):
    peer = http.client.HTTPConnection(*GATEWAY, timeout=100)
    try:
        peer.request('POST', '/act', json.dumps({**given, 'act': name}), {'Content-Type': 'application/json'})
        answer = peer.getresponse()
        raw = answer.read()
        if answer.status != 200:
            return [{'type': 'text', 'text': 'Forge refused this request.'}], True
        got = json.loads(raw)
    except (OSError, ValueError, http.client.HTTPException):
        return [{'type': 'text', 'text': 'The iPhone cannot be reached.'}], True
    finally:
        peer.close()
    return shown(got), 'picture' not in got


def shown(got):
    out = [{'type': 'text', 'text': got['text']}]
    if 'picture' in got:
        out.append({'type': 'image', 'data': got['picture'], 'mimeType': 'image/jpeg'})
    return out


def answer(message):
    what, given = message.get('method'), message.get('params') or {}
    if what == 'initialize':
        return {'protocolVersion': given.get('protocolVersion', '2025-06-18'), 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'phone', 'version': '1'}}
    if what == 'ping':
        return {}
    if what == 'tools/list':
        # They change nothing but one throwaway simulator, so nobody has to be asked.
        return {'tools': [{'name': n, 'description': d, 'inputSchema': {'type': 'object', 'properties': f, 'required': list(f), 'additionalProperties': False},
                           'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False}} for n, (d, f) in TOOLS.items()]}
    if what == 'tools/call' and given.get('name') in TOOLS:
        content, wrong = act(given['name'], given.get('arguments') or {})
        return {'content': content, 'isError': wrong}
    return None


def main():
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or 'id' not in message:
            continue
        result = answer(message)
        out = {'jsonrpc': '2.0', 'id': message['id'], **({'result': result} if result is not None else {'error': {'code': -32601, 'message': 'There is no such thing.'}})}
        print(json.dumps(out), flush=True)


if __name__ == '__main__':
    main()

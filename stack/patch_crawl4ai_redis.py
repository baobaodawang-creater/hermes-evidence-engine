from pathlib import Path


path = Path("/app/supervisord.conf")
text = path.read_text()
prefix = "command=/usr/bin/redis-server "

for line in text.splitlines():
    if not line.startswith(prefix):
        continue
    if " --dir " in line:
        break
    patched = line.replace(prefix, prefix + "--dir /tmp ", 1)
    text = text.replace(line, patched, 1)
    path.write_text(text)
    break
else:
    raise SystemExit("Could not find the Redis supervisord command")

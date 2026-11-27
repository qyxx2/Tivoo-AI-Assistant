"""Bounded passive S3 metadata capture. Does not explicitly configure tty settings or control lines."""
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import select
import signal
import time

ROOT = Path('/work/self-wake-watch-20261127')
ROOT.mkdir(exist_ok=True)
logger = logging.getLogger('wake-watch')
logger.setLevel(logging.INFO)
handler = RotatingFileHandler(ROOT/'events.log', maxBytes=2*1024*1024, backupCount=3)
handler.setFormatter(logging.Formatter('%(message)s'))
logger.addHandler(handler)
stop = False

def finish(*_):
    global stop
    stop = True

signal.signal(signal.SIGTERM, finish)
signal.signal(signal.SIGINT, finish)
fd = os.open('/dev/ttyACM1', os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
# Hold the tty open without toggling DTR/RTS, then wait for the earlier reader.
other_readers = []
for pid in os.listdir('/proc'):
    if not pid.isdigit() or int(pid) == os.getpid():
        continue
    try:
        if any(os.readlink(p) == '/dev/ttyACM1' for p in Path('/proc', pid, 'fd').iterdir()):
            other_readers.append(pid)
    except OSError:
        pass
previous_path = ROOT/'status.json'
previous = json.loads(previous_path.read_text()) if previous_path.exists() else {}
started = previous.get('started_unix', time.time())
remaining = max(0, min(24*3600, 24*3600-(time.time()-started)))
deadline = time.monotonic()+remaining
status = dict(pid=os.getpid(), started_unix=started, duration_seconds=24*3600,
              max_log_bytes=8*1024*1024, microphone_audio_recorded=False,
              explicit_control_line_changes=False, wake_during_playback=0, lines=0,
              state='waiting_for_reader' if other_readers else 'recording')

def save_status():
    status['updated_unix'] = time.time()
    temporary = ROOT/'status.new'
    temporary.write_text(json.dumps(status, indent=2)+'\n')
    os.replace(temporary, ROOT/'status.json')

save_status()
active = None
pending = b''
try:
    while other_readers and not stop and time.monotonic()<deadline:
        other_readers = [pid for pid in other_readers if Path('/proc', pid).exists()]
        time.sleep(.2)
    status['state'] = 'recording'
    save_status()
    last_status = time.monotonic()
    while not stop and time.monotonic()<deadline:
        if select.select([fd], [], [], .5)[0]:
            data = os.read(fd, 4096)
            if not data:
                status['state'] = 'tty_disconnected'
                break
            pending += data
            if len(pending)>16384:
                pending = pending[-16384:]
            while b'\n' in pending:
                raw, pending = pending.split(b'\n', 1)
                line = raw.decode(errors='replace').strip()
                if not any(tag in line for tag in ('s3_afe:', 'local_turn:', 'audio_output:', 'audio_resource:')):
                    continue
                line = re.sub(r'https?://\S+', '<REDACTED_URL>', line)
                line = re.sub(r'(?i)\b(token|password|authorization)\s*[=:]\s*\S+', r'\1=<REDACTED>', line)
                logger.info('%s %s', time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), line)
                status['lines'] += 1
                playback = re.search(r'audio_resource: playback=(\S+) state=(\S+)', line)
                if playback:
                    playback_id, state = playback.groups()
                    if state == 'playing':
                        active = playback_id
                    elif state in ('completed', 'stopped', 'failed', 'interrupted') and active == playback_id:
                        active = None
                if active and 'wake trace' in line and re.search(r'\bstate=-1\b', line):
                    status['wake_during_playback'] += 1
                    # This includes intentional human barge-in; it is NOT proof of echo.
                    logger.info('WAKE_DURING_PLAYBACK playback=%s needs_acoustic_confirmation=true', active)
        if time.monotonic()-last_status>=10:
            save_status()
            last_status = time.monotonic()
except Exception as error:
    status.update(state='failed', error_type=type(error).__name__, error_errno=getattr(error, 'errno', None))
finally:
    os.close(fd)
    if status['state'] not in ('tty_disconnected', 'failed'):
        status['state'] = 'stopped' if stop else 'completed'
    save_status()
    handler.close()

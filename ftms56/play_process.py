"""Nonblocking supervisor for the optional Play proxy process."""
from collections import deque
import json
import os
from pathlib import Path
import subprocess
import sys
import time


class PlayProcess:
    def __init__(self,config_path):
        self.config_path=Path(config_path).expanduser() if config_path else None
        self.events=deque(maxlen=4096)
        self.process=None;self.buffer=bytearray();self.latest=None;self.updated=None;self.error=None;self.stop_requested=False

    def start(self):
        if self.process and self.process.poll() is None:return
        if not self.config_path or not self.config_path.is_file():
            raise ValueError('Configure play_proxy_config before starting the Play proxy')
        if self.process:self.close()
        self.stop_requested=False
        self.error=None;self.latest=None;self.updated=None;self.buffer.clear();self.events.clear()
        self.process=subprocess.Popen([sys.executable,'-m','ftms56.play_proxy',str(self.config_path)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,start_new_session=True)
        os.set_blocking(self.process.stdout.fileno(),False)
        os.set_blocking(self.process.stdin.fileno(),False)

    def command(self,command):
        if not self.process or self.process.poll() is not None:raise ValueError('Play proxy is not running')
        wire=json.dumps(command).encode()+b'\n'
        self.error=None
        if command=={'action':'stop'}:self.stop_requested=True
        try:
            if os.write(self.process.stdin.fileno(),wire)!=len(wire):raise OSError('Incomplete controller command')
        except OSError as e:raise ValueError(f'Could not send controller command: {e}')

    def tick(self):
        if not self.process:return
        try:
            while True:
                data=os.read(self.process.stdout.fileno(),16384)
                if not data:break
                self.buffer.extend(data)
                if len(self.buffer)>131072:raise ValueError('Controller status exceeds size limit')
                while b'\n' in self.buffer:
                    line,_,self.buffer=self.buffer.partition(b'\n')
                    row=json.loads(line)
                    if 'trace_event' in row:
                        self.events.append(dict(diagnostic=True,**row['trace_event']))
                    elif 'shift_event' in row:
                        self.events.append(row['shift_event'])
                    elif 'fatal_error' in row or 'command_error' in row:
                        self.error=row.get('fatal_error',row.get('command_error'))
                    else:self.latest=row;self.updated=time.monotonic()
        except BlockingIOError:pass
        except (OSError,ValueError) as e:self.error=str(e);self.process.terminate()
        if self.process.poll() is not None:
            if not self.stop_requested or self.process.returncode:
                self.error=self.error or 'Play proxy stopped'
            self.process.stdin.close();self.process.stdout.close();self.process=None

    def status(self):
        running=bool(self.process and self.process.poll() is None)
        fresh=running and self.updated is not None and time.monotonic()-self.updated<5
        result=dict(implemented=True,configured=bool(self.config_path),enabled=running,ready=False,
                    swap_active=False,repeat_rate=0,repeat_delay_ms=100,single_press_ms=0,queued_shifts=0,fast_release=False,max_auto_shifts=5,hardware_enabled=False,ready_sides=[],state='Proxy stopped',sides={})
        if fresh:result.update(self.latest)
        elif running:result['state']='Starting Play proxy' if self.updated is None else 'Play proxy status stale'
        result['error']=self.error
        return result

    def close(self):
        if self.process:
            if self.process.poll() is None:
                self.process.terminate()
                try:self.process.wait(timeout=15)
                except subprocess.TimeoutExpired:self.process.kill();self.process.wait(timeout=2)
            self.process.stdin.close();self.process.stdout.close();self.process=None

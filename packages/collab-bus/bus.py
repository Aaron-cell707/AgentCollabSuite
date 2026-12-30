import argparse, json, os, re, subprocess, sys, time, webbrowser
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

ROOT = Path(__file__).resolve().parent

def clean(s):
    s = re.sub(r'(?i)(bearer\s+|(?:api[_-]?key|token|password|secret|密码)["\x27]?\s*[:=]\s*["\x27]?)[^\s,"\x27}]+', r'\1***', s)
    return re.sub(r'(?:sk-|ghp_|github_pat_)[\w-]{8,}', '***', s)

@contextmanager
def locked(log):
    log.parent.mkdir(exist_ok=True)
    with log.open('a+b') as f:
        if os.name == 'nt':
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        yield f

def registry():
    return Path(os.getenv('CB_REGISTRY') or ROOT/'.collab'/'projects.json')

def register_project(project):
    if os.getenv('CB_NO_REGISTER') == '1':
        return
    try:
        reg = registry()
        data = json.loads(reg.read_text(encoding='utf-8')) if reg.is_file() else []
        path = str(Path(project).resolve())
        if not isinstance(data, list): data = []
        if path not in data:
            reg.parent.mkdir(parents=True, exist_ok=True)
            tmp = reg.with_name(f'{reg.name}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(data+[path], ensure_ascii=False), encoding='utf-8')
            tmp.replace(reg)
    except Exception:
        pass

def registered_projects(primary):
    out = [Path(primary).resolve()]
    try:
        raw = json.loads(registry().read_text(encoding='utf-8')) if registry().is_file() else []
    except Exception:
        raw = []
    for item in raw if isinstance(raw, list) else []:
        try:
            p = Path(item).resolve()
            if p not in out and p.is_dir() and (p/'.collab'/'events.jsonl').is_file():
                out.append(p)
        except (OSError, TypeError, ValueError):
            continue
    return out

def project_names(primary):
    names = {}
    for p in registered_projects(primary):
        n, i = p.name, 1
        while n in names:
            i += 1; n = f'{p.name}-{i}'
        names[n] = p
    return names

def summarize(events):
    tasks = {}
    for e in events:
        k = e['task_id']
        t = tasks.setdefault(k, dict(task_id=k, title=e['summary'], ts=e['ts'],
            from_agent=e['from_agent'], to_agent=e['to_agent'], thread=e.get('thread') or k,
            from_model='', to_model=e.get('model',''), project=e.get('project','')))
        if e['kind'] == 'task.review':
            if e['from_agent'].casefold() == t['from_agent'].casefold() and e.get('model'):
                t['from_model'] = e['model']
            continue
        if e['kind'] == 'task.reply' and e.get('model'):
            t['to_model'] = e['model']
        t.update(status=e['status'], updated=e['ts'], summary=e['summary'])
    return dict(tasks=list(reversed(list(tasks.values()))), events=events)

def state(log):
    events = []
    if log.exists():
        with locked(log) as f:
            f.seek(0)
            events = [json.loads(line) for line in f if line.strip()]
    return summarize(events)

def hub_state(primary):
    primary, rows = Path(primary).resolve(), []
    for pname, p in project_names(primary).items():
        log = p/'.collab'/'events.jsonl'
        try:
            if not log.is_file():
                continue
            with locked(log) as f:
                f.seek(0)
                events = [json.loads(line) for line in f if line.strip()]
        except Exception:
            continue
        for e in events:
            d = dict(e, project=pname)
            if p != primary:
                d.update(task_id=f'{pname}:{e["task_id"]}',
                         thread=f'{pname} / {e.get("thread") or e["task_id"]}')
            rows.append((e['ts'], pname, e['task_id'], d))
    rows.sort(key=lambda r: r[:3])
    d = summarize([dict(r[3], id=i) for i, r in enumerate(rows, 1)])
    d['tasks'].sort(key=lambda t: t.get('updated') or t['ts'], reverse=True)
    return d

def body_path(hub, base, key, side):
    if hub and ':' in key:
        pname, _, key = key.partition(':')
        p = project_names(base.parent).get(pname)
        if not p or not re.fullmatch('T[0-9]{3,}', key):
            return None
        base = p/'.collab'
    elif not re.fullmatch('T[0-9]{3,}', key):
        return None
    path = base/'tasks'/key/(side+'.md')
    return path if path.is_file() and base.resolve() in path.resolve().parents else None

def change(log, a):
    with locked(log) as f:
        f.seek(0)
        events = [json.loads(line) for line in f if line.strip()]
        k = getattr(a, 'task', None)
        if a.cmd == 'dispatch':
            n = max((int(e['task_id'][1:]) for e in events), default=0)
            while True:
                n += 1
                k = f'T{n:03d}'
                folder = log.parent / 'tasks' / k
                if not folder.exists():
                    folder.mkdir(parents=True)
                    break
            src, dst, kind, status, summary = a.sender, a.to, 'task.dispatch', 'queued', a.title
        else:
            history = [e for e in events if e['task_id'] == k]
            if not history:
                raise ValueError('任务不存在')
            first, last = history[0], history[-1]
            src, dst = first['to_agent'], first['from_agent']
            if a.cmd == 'note':
                src, dst = a.sender, first['to_agent']
                kind, status, summary = 'task.review', last['status'], a.summary
            elif a.cmd == 'read':
                if last['status'] != 'queued':
                    return k
                kind, status, summary = 'task.picked', 'running', '读取任务'
            else:
                if last['status'] in ('done','failed'):
                    raise ValueError('已回单，拒绝覆盖')
                if a.sender.casefold() != src.casefold():
                    raise ValueError('回单方与接收方不符')
                kind, status, summary = 'task.reply', a.status, a.summary
        rel = f'tasks/{k}/' + ('out.md' if a.cmd == 'reply' else 'in.md')
        path = log.parent / rel
        thread = (first.get('thread') or k) if a.cmd != 'dispatch' else k
        if a.cmd == 'note':
            rel = ''
        elif a.cmd != 'read':
            body = a.body if a.body is not None else Path(a.body_file).read_text(encoding='utf-8-sig')
            if not body.strip():
                raise ValueError('正文不能为空')
            tmp = path.with_suffix('.tmp')
            tmp.write_bytes(clean(body).encode())
            tmp.replace(path)
        elif not path.is_file():
            raise ValueError('指令文件缺失')
        event = dict(id=len(events)+1, ts=datetime.now(timezone.utc).isoformat(),
                     task_id=k, from_agent=clean(src), to_agent=clean(dst), kind=kind,
                     status=status, summary=clean(summary), body_path=rel,
                     thread=clean(getattr(a,'thread',None) or thread), model=clean(getattr(a,'model','')))
        f.seek(0,2)
        f.write((json.dumps(event, ensure_ascii=False)+'\n').encode())
        f.flush()
        return k

def quota():
    try:
        out = subprocess.run(['agy','usage'], capture_output=True, encoding='utf-8', timeout=15,
            check=True, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    result = {}
    for line in out.splitlines():
        m = re.match(r'^(Gemini Models|Claude and GPT models)\s+(Weekly|Five Hour) Limit Remaining\s+(\d{1,3})%(?:\s|$)', line, re.I)
        if m and int(m[3]) <= 100:
            group = 'Gemini' if m[1].lower().startswith('gemini') else 'Claude&GPT'
            result.setdefault(group,{})['5h' if m[2].lower()=='five hour' else 'Weekly'] = int(m[3])
    return result or None

def server(log, port, hub=False):
    lock, expires, cached = Lock(), 0, None
    def refresh():
        nonlocal expires, cached
        value = quota()
        with lock:
            if value is not None:
                cached = value
            expires = time.monotonic()+60

    def usage():
        with lock:
            if time.monotonic() >= expires and not (http.worker and http.worker.is_alive()):
                http.worker = Thread(target=refresh, daemon=True)
                http.worker.start()
            return {a:dict(quota=cached if a=='Antigravity' else None)
                    for a in ('Antigravity','Codex','Doubao','WorkBuddy')}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            url = urlsplit(self.path)
            q = dict((k,v[0]) for k,v in parse_qs(url.query).items())
            k, side = q.get('task',''), q.get('side','')
            if self.headers.get('Host','').split(':')[0] not in ('127.0.0.1','localhost'):
                return self.send_error(403)
            if url.path in ('/', '/web_hud.html'):
                mime, data = 'text/html', (ROOT/'web_hud.html').read_bytes()
            elif url.path == '/api/usage':
                mime, data = 'application/json', json.dumps(usage()).encode()
            elif url.path == '/api/state':
                mime, data = 'application/json', json.dumps(hub_state(log.parent.parent) if hub else state(log)).encode()
            elif url.path == '/api/body' and side in ('in','out'):
                path = body_path(hub, log.parent, k, side)
                if not path:
                    return self.send_error(404)
                mime, data = 'text/plain', path.read_bytes()
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header('Content-Type',mime+'; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    http = ThreadingHTTPServer(('127.0.0.1',port), Handler)
    http.worker = None
    if port:
        usage()
    return http

def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in 'dispatch read reply note wait list hud'.split():
        s = sub.add_parser(name)
        s.add_argument('--project', default='.')
        if name in ('read','reply','note','wait'):
            s.add_argument('task')
        if name in ('dispatch','reply','note'):
            s.add_argument('--from',dest='sender',required=True)
            s.add_argument('--model',default='')
        if name in ('dispatch','reply'):
            s.add_argument('--thread')
            g = s.add_mutually_exclusive_group(required=True)
            g.add_argument('--body')
            g.add_argument('--body-file')
        if name == 'dispatch':
            s.add_argument('--to',required=True)
            s.add_argument('--title',required=True)
        if name in ('reply','note'):
            s.add_argument('--summary',required=True)
        if name == 'reply':
            s.add_argument('--status',choices=['done','failed'],required=True)
        if name == 'wait':
            s.add_argument('--timeout',type=float,default=600)
        if name == 'hud':
            s.add_argument('--port',type=int,default=18765)
            s.add_argument('--all',action='store_true')
            s.add_argument('--open',action='store_true')
    a = p.parse_args()
    project = Path(a.project).resolve(strict=True)
    log = project/'.collab'/'events.jsonl'
    if a.cmd == 'hud':
        with server(log, a.port, project == ROOT or a.all) as http:
            url = f'http://127.0.0.1:{http.server_port}/'
            print(url,flush=True)
            if a.open:
                webbrowser.open(url)
            if os.getenv('CB_TEST_STOP') == '1' and not sys.stdin.isatty():
                def stop():
                    if sys.stdin.readline().strip() == 'stop':
                        http.shutdown()
                Thread(target=stop,daemon=True).start()
            http.serve_forever()
    elif a.cmd == 'list':
        for t in state(log)['tasks']:
            print(t['task_id'],t['status'],t['from_agent'],'->',t['to_agent'],t['title'])
    elif a.cmd == 'wait':
        end = time.monotonic()+a.timeout
        while True:
            t = next((t for t in state(log)['tasks'] if t['task_id']==a.task),None)
            if not t:
                raise ValueError('任务不存在')
            out = log.parent/'tasks'/a.task/'out.md'
            if t['status'] in ('done','failed') and out.is_file():
                print(t['status'], t['summary'])
                print(out.read_text(encoding='utf-8'))
                return
            if time.monotonic() >= end:
                raise ValueError('等待超时，尚未收到完整回单')
            time.sleep(.3)
    else:
        k = change(log,a)
        register_project(project)
        if a.cmd == 'dispatch':
            line = f'请运行 {ROOT / "cb.cmd"} read --project "{project}" {k} 并执行，完成后用同一 cb.cmd reply 回单。'
            print(line)
            if os.name == 'nt' and not os.getenv('CB_NO_CLIP'):
                try:
                    subprocess.run(['clip.exe'],input=line.encode('utf-16le'),check=True,timeout=5)
                except (OSError,subprocess.SubprocessError):
                    print('剪贴板不可用，请复制上方口令',file=sys.stderr)
        elif a.cmd == 'read':
            print((log.parent/'tasks'/k/'in.md').read_text(encoding='utf-8'))
        else:
            print(k,getattr(a,'status','review'))

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError,ValueError) as exc:
        sys.exit(str(exc))

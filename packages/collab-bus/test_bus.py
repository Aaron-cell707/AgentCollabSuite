import json, os, socket, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from urllib.request import build_opener, ProxyHandler
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parent
ENV = dict(os.environ, CB_NO_CLIP='1', PYTHONIOENCODING='utf-8', CB_NO_REGISTER='1')
CMD = [str(ROOT/'cb.cmd')] if os.name=='nt' else [sys.executable,'-B',str(ROOT/'bus.py')]

class BusTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='.cb-test-中文 空格',dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.p = temp.name

    def call(self, cmd, *args, ok=True):
        r = subprocess.run(CMD+[cmd,'--project',self.p,*args],env=ENV,
                           capture_output=True,encoding='utf-8',timeout=15)
        self.assertEqual(r.returncode==0,ok,r.stderr)
        return r.stdout

    def dispatch(self):
        return self.call('dispatch','--from','codex','--to','doubao','--title','测试',
                         '--body','核对中文 token=abcdefghijk')

    def test_thread_review(self):
        import bus
        self.call('dispatch','--from','A','--to','B','--thread','多轮','--model','M','--title','t','--body','in')
        self.call('read','T001')
        self.call('reply','T001','--from','B','--thread','多轮','--model','N','--summary','ok','--body','out','--status','done')
        self.call('note','T001','--from','A','--model','X','--summary','通过')
        d = bus.state(Path(self.p)/'.collab/events.jsonl')
        self.assertEqual([e['thread'] for e in d['events']], ['多轮']*4)
        self.assertEqual(d['events'][-1]['kind'],'task.review')
        self.assertEqual([d['tasks'][0][k] for k in ('from_model','to_model','thread')],['X','N','多轮'])
        self.assertEqual(self.call('wait','T001').strip(),'done ok\nout')

    def test_quota(self):
        import bus
        from unittest.mock import patch
        with patch('bus.subprocess.run') as run:
            run.return_value.stdout = 'Gemini Models\tWeekly Limit Remaining\t0%\nClaude and GPT models\tFive Hour Limit Remaining\t100%'
            self.assertEqual(bus.quota(),{'Gemini':{'Weekly':0},'Claude&GPT':{'5h':100}})
            run.side_effect = subprocess.TimeoutExpired('agy',15)
            self.assertIsNone(bus.quota())

    def test_async_usage(self):
        import bus, threading
        from unittest.mock import patch
        gate = threading.Event()
        def slow(*args, **kwargs):
            gate.wait(6)
            return subprocess.CompletedProcess(args,0,'Gemini Models\tFive Hour Limit Remaining\t79%')
        with bus.server(Path(self.p)/'events.jsonl',0) as http, patch('bus.subprocess.run',side_effect=slow) as run:
            def get(path='usage'):
                with build_opener(ProxyHandler({})).open(f'http://127.0.0.1:{http.server_port}/api/{path}',timeout=2) as r:
                    return json.load(r)
            thread = threading.Thread(target=http.serve_forever)
            thread.start()
            try:
                self.assertIsNone(get()['Antigravity']['quota'])
                self.assertIsNone(get()['Doubao']['quota'])
                self.assertEqual(get('state')['tasks'],[])
                gate.set()
                http.worker.join(2)
                self.assertEqual(get()['Antigravity']['quota'],{'Gemini':{'5h':79}})
                self.assertEqual(run.call_count,1)
                self.assertEqual(run.call_args.kwargs['timeout'],15)
            finally:
                gate.set()
                http.shutdown()
                thread.join()
                if http.worker: http.worker.join()

    def test_flow(self):
        self.assertIn('T001',self.dispatch())
        self.assertIn('queued',self.call('list'))
        self.assertEqual(self.call('read','T001').strip(),'核对中文 token=***')
        self.assertIn('running',self.call('list'))
        out = Path(self.p)/'回报 正文.md'
        out.write_text('全文一\n全文二',encoding='utf-8')
        self.call('reply','T001','--from','Doubao','--status','done',
                  '--summary','核对完毕','--body-file',str(out))
        self.assertIn('done',self.call('list'))
        self.assertIn('核对完毕\n全文一\n全文二',self.call('wait','T001','--timeout','1'))
        proc = subprocess.Popen(CMD+['hud','--project',self.p,'--port','0'],
            stdout=subprocess.PIPE,stdin=subprocess.PIPE,env=dict(ENV,CB_TEST_STOP='1'),encoding='utf-8',
            creationflags=getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0))
        try:
            url = proc.stdout.readline().strip()
            self.assertTrue(url.startswith('http://127.0.0.1:'))
            def get(path):
                with build_opener(ProxyHandler({})).open(url+path,timeout=4) as r:
                    self.assertEqual(r.status,200)
                    return r.read().decode()
            self.assertIn('CollabBus',get(''))
            data = json.loads(get('api/state'))
            self.assertEqual(data['tasks'][0]['thread'],'T001')
            self.assertEqual([e['status'] for e in data['events']],['queued','running','done'])
            self.assertEqual(data['tasks'][0]['status'],'done')
            self.assertEqual(get('api/body?task=T001&side=out'),'全文一\n全文二')
            with self.assertRaises(HTTPError) as caught:
                get('api/body?task=..&side=in')
            with caught.exception as error:
                self.assertEqual(error.code, 404)
        finally:
            proc.communicate(input='stop\n', timeout=8)
            self.assertEqual(proc.returncode,0)
        with socket.socket() as sock:
            sock.settimeout(1)
            self.assertNotEqual(sock.connect_ex(('127.0.0.1',int(url.rstrip('/').split(':')[-1]))),0)

    def test_failure(self):
        self.dispatch()
        self.call('wait','T001','--timeout','0',ok=False)
        self.assertIn('queued',self.call('list'))
        self.call('read','T001')
        args = ('T001','--from','doubao','--status','failed','--summary','阻塞','--body','原因')
        self.call('reply',*args)
        self.call('note','T001','--from','codex','--summary','重试')
        self.call('reply',*args,ok=False)
        self.call('read','T001')
        self.assertIn('failed',self.call('list'))
        self.assertIn('T002',self.dispatch())

    @staticmethod
    def multiline_body(kind):
        lines = [
            f'# {kind}：多行正文完整性测试',
            '',
            '中英文混排：CollabBus 在 Windows 上使用 Python 3.9+ 运行，English mixed with 中文与数字 1234567890。',
            '',
            '## 一、Markdown 标题与列表',
            '',
            '- 派单：dispatch --from / --to / --title',
            '- 接单：read',
            '  1. 子项一：核对状态 queued 到 running',
            '  2. 子项二：核对正文 UTF-8 编码',
            '- 回单：reply --status done 或 failed',
            '',
            '## 二、Windows 路径',
            '',
            r'- 项目目录：D:\Projects\CollabBus',
            r'- 任务文件：D:\Projects\CollabBus\.collab\tasks\T001\reply-body.md',
            r'- 用户目录：C:\Users\Example\AppData\Local\Temp\collab bus\输入 文件.md',
            '',
            '## 三、特殊字符',
            '',
            '& | < > % ^ ! ( ) [ ] { } ; , . = + - _ / \\ \' " ` ~ @ # $ * ?',
            '组合示例：a&b|c<d>e%PATH% 与 100% 完成 & 无截断',
            '',
            '## 四、长正文填充（总长不少于 3000 字符）',
            '',
        ]
        for i in range(1, 61):
            lines.append(f'{i:03d}. 填充段落：多行正文完整性检查 line-{i:03d} — '
                         'ABCDEFGHIJKLMNOPQRSTUVWXYZ abcdefghijklmnopqrstuvwxyz 0123456789。')
        lines += ['', '## 五、末尾完整性标记', '', 'COLLABBUS-MULTILINE-END-OK']
        return '\n'.join(lines)

    def test_multiline_body_file(self):
        in_body = self.multiline_body('派单正文 Dispatch')
        out_body = self.multiline_body('回单正文 Reply')
        for body in (in_body, out_body):
            self.assertGreaterEqual(len(body), 3000)
            self.assertTrue(body.endswith('COLLABBUS-MULTILINE-END-OK'))
            for part in ('中文', 'English', '\n\n', '## ', '- ', 'C:\\Users\\', '& | < > %'):
                self.assertIn(part, body)
        in_file = Path(self.p)/'派单 正文.md'
        in_file.write_text(in_body, encoding='utf-8')
        self.assertIn('T001', self.call('dispatch', '--from', 'codex', '--to', 'doubao',
                                        '--title', '多行正文测试', '--body-file', str(in_file)))
        task_dir = Path(self.p)/'.collab'/'tasks'/'T001'
        self.assertEqual((task_dir/'in.md').read_text(encoding='utf-8'), in_body)
        self.assertEqual(self.call('read', 'T001').rstrip('\n'), in_body)
        out_file = task_dir/'reply-body.md'
        out_file.write_text(out_body, encoding='utf-8')
        self.call('reply', 'T001', '--from', 'doubao', '--status', 'done',
                  '--summary', '多行正文校验', '--body-file', str(out_file))
        self.assertEqual((task_dir/'out.md').read_text(encoding='utf-8'), out_body)
        waited = self.call('wait', 'T001', '--timeout', '2')
        self.assertEqual(waited.rstrip('\n'), 'done 多行正文校验\n' + out_body)
        proc = subprocess.Popen(CMD+['hud', '--project', self.p, '--port', '0'],
            stdout=subprocess.PIPE, stdin=subprocess.PIPE, env=dict(ENV, CB_TEST_STOP='1'), encoding='utf-8',
            creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
        try:
            url = proc.stdout.readline().strip()
            self.assertTrue(url.startswith('http://127.0.0.1:'))
            def get(path):
                with build_opener(ProxyHandler({})).open(url+path, timeout=4) as r:
                    self.assertEqual(r.status, 200)
                    return r.read().decode('utf-8')
            self.assertEqual(get('api/body?task=T001&side=in'), in_body)
            self.assertEqual(get('api/body?task=T001&side=out'), out_body)
        finally:
            proc.communicate(input='stop\n', timeout=8)
            self.assertEqual(proc.returncode, 0)

    def test_multi_project_hub(self):
        temp = tempfile.TemporaryDirectory(prefix='.cb-hub-', dir=ROOT)
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        pa, pb = base/'ProjA', base/'ProjB'
        for project in (pa, pb):
            (project/'.collab').mkdir(parents=True)
        evil = base/'Evil'/'.collab'/'tasks'/'T001'
        evil.mkdir(parents=True)
        (evil/'out.md').write_text('未登记', encoding='utf-8')
        reg = base/'projects.json'
        env = dict(ENV)
        env.pop('CB_NO_REGISTER', None)
        env['CB_REGISTRY'] = str(reg)
        def call(project, cmd, *args, ok=True):
            r = subprocess.run(CMD+[cmd, '--project', str(project), *args], env=env,
                               capture_output=True, encoding='utf-8', timeout=15)
            self.assertEqual(r.returncode == 0, ok, r.stderr)
            return r.stdout
        call(pa, 'dispatch', '--from', 'A', '--to', 'B', '--title', '甲任务', '--body', 'A in')
        call(pb, 'dispatch', '--from', 'C', '--to', 'D', '--thread', 'BSOD-20261226',
             '--title', '乙任务', '--body', 'B in')
        call(pa, 'note', 'T001', '--from', 'A', '--summary', '复核甲')
        call(pb, 'read', 'T001')
        call(pb, 'reply', 'T001', '--from', 'D', '--status', 'done', '--summary', '乙完成', '--body', 'B out')
        self.assertEqual(json.loads(reg.read_text(encoding='utf-8')), [str(pa.resolve()), str(pb.resolve())])
        proc = subprocess.Popen(CMD+['hud', '--project', str(pa), '--all', '--port', '0'],
            stdout=subprocess.PIPE, stdin=subprocess.PIPE, env=dict(env, CB_TEST_STOP='1'), encoding='utf-8',
            creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
        try:
            url = proc.stdout.readline().strip()
            self.assertTrue(url.startswith('http://127.0.0.1:'))
            def get(path):
                with build_opener(ProxyHandler({})).open(url+path, timeout=4) as r:
                    self.assertEqual(r.status, 200)
                    return r.read().decode('utf-8')
            data = json.loads(get('api/state'))
            stamps = [e['ts'] for e in data['events']]
            self.assertEqual(len(stamps), 5)
            self.assertEqual(stamps, sorted(stamps))
            self.assertEqual([e['id'] for e in data['events']], list(range(1, 6)))
            self.assertEqual({e['project'] for e in data['events']}, {'ProjA', 'ProjB'})
            by = {t['task_id']: t for t in data['tasks']}
            self.assertEqual(sorted(by), ['ProjB:T001', 'T001'])
            self.assertEqual([t['task_id'] for t in data['tasks']], ['ProjB:T001', 'T001'])
            self.assertEqual((by['T001']['project'], by['T001']['thread'], by['T001']['status']),
                             ('ProjA', 'T001', 'queued'))
            self.assertEqual((by['ProjB:T001']['project'], by['ProjB:T001']['thread'], by['ProjB:T001']['status']),
                             ('ProjB', 'ProjB / BSOD-20261226', 'done'))
            self.assertEqual(get('api/body?task=ProjB:T001&side=out'), 'B out')
            self.assertEqual(get('api/body?task=ProjB:T001&side=in'), 'B in')
            self.assertEqual(get('api/body?task=T001&side=in'), 'A in')
            for bad in ('Evil:T001', '..:T001', 'ProjB:..', 'ProjB:%2E%2E', 'ProjB:T001:extra',
                        'ProjA:%2E%2E%2FProjB', 'ProjB%2F..%2FProjA:T001'):
                with self.assertRaises(HTTPError, msg=bad) as caught:
                    get('api/body?task='+bad+'&side=out')
                with caught.exception as error:
                    self.assertEqual(error.code, 404, bad)
            with self.assertRaises(HTTPError) as caught:
                get('api/body?task=T001&side=../out')
            with caught.exception as error:
                self.assertEqual(error.code, 404)
        finally:
            proc.communicate(input='stop\n', timeout=8)
            self.assertEqual(proc.returncode, 0)

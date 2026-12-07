#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""delivery-gate：交付仓的推送门禁、文档自检、写操作退出码。

子命令：
  gate.py pre-push [--root DIR] [--json]   推送前：测试改动检查 + 文档检查 + 测试 + delivery_check
  gate.py docs [--all|--changed] [--json]  文档断链/过期/疑似密钥
  gate.py write --label X --cmd "..." [--verify-cmd "..."] [--timeout 120]
  gate.py push [remote] [branch] [--timeout 180] [git push 额外参数...]

退出码（所有子命令统一）：
  0 成功
  1 失败，且确认未写 / 测试不过 / 文档有错
  2 被规则拦住（配置缺失、hook 未装、测试文件被改、输入不合法）
  3 结果未知（超时 / 写后回读失败），必须先只读回查，禁止直接重跑
"""
import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

OK, FAIL, RULE, UNKNOWN = 0, 1, 2, 3
SKIP_DIRS = {'.git', 'node_modules', '.venv', 'venv', 'dist', 'build', '.next',
             '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache'}
ASSERT_RE = re.compile(
    r'(?i)\b(assert\w*|expect\s*\(|should\b|toBe|toEqual|toMatch|toContain|'
    r'toHaveBeenCalled|pytest\.raises|unittest\.)')
DATE_RE = re.compile(r'(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})')
SECRET_RES = [
    re.compile(r'\bsk-[A-Za-z0-9]{20,}'),
    re.compile(r'\bghp_[A-Za-z0-9]{20,}'),
    re.compile(r'\bgithub_pat_[A-Za-z0-9_]{20,}'),
    re.compile(r'\bcph_[A-Za-z0-9_\-]{20,}'),
    re.compile(r'\bAKIA[0-9A-Z]{16}\b'),
    re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    re.compile(r'(?i)(password|passwd|secret|token)\s*[:=]\s*[\'"]([^\'"]{8,})[\'"]'),
]
SECRET_PLACEHOLDER = re.compile(
    r'(?i)(redacted|example|your[_-]|xxx+|placeholder|changeme|\*\*\*|<[^>]+>|\$\{|\.\.\.)')


def eprint(*a):
    print(*a, file=sys.stderr)


def jprint(obj):
    print(json.dumps(obj, ensure_ascii=False, sort_keys=True))


def run(cmd, cwd, timeout, env_extra=None):
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    try:
        p = subprocess.run(cmd, shell=True, cwd=cwd, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, env=env)
        return {'code': p.returncode, 'stdout': p.stdout or '',
                'stderr': p.stderr or '', 'timeout': False}
    except subprocess.TimeoutExpired as e:
        def dec(x):
            if isinstance(x, bytes):
                return x.decode('utf-8', 'replace')
            return x or ''
        return {'code': None, 'stdout': dec(e.stdout),
                'stderr': dec(e.stderr), 'timeout': True}


def git(root, *args, timeout=30):
    cmd = 'git ' + ' '.join(shlex.quote(str(a)) for a in args)
    r = run(cmd, root, timeout)
    return r['code'], (r['stdout'] or '').strip(), (r['stderr'] or '').strip()


def repo_root(path):
    code, out, _ = git(path, 'rev-parse', '--show-toplevel')
    if code != 0 or not out:
        raise SystemExit(RULE)
    return out


def load_config(root):
    p = Path(root) / 'delivery-gate.json'
    cfg = {
        'test_cmd': None,
        'test_timeout': 900,
        'test_globs': ['tests/', 'test_', '_test.', '.test.', '.spec.', '__tests__/'],
        'docs_globs': ['*.md'],
        'skip_docs': False,
        'skip_tests': False,
        'delivery_check_file': None,
        'test_output': '.git/delivery-gate/test-output.txt',
        'allow_no_tests': False,
    }
    if not p.exists():
        return None, f'缺 {p}，门禁未安装：先跑 install.sh'
    try:
        user = json.loads(p.read_text(encoding='utf-8'))
    except Exception as e:
        return None, f'{p} 不是合法 JSON：{e}'
    cfg.update(user)
    return cfg, None


def upstream_base(root):
    code, out, _ = git(root, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}')
    if code == 0 and out:
        return out
    for cand in ('origin/main', 'origin/master'):
        if git(root, 'rev-parse', '--verify', '--quiet', cand)[0] == 0:
            return cand
    return None


def changed_files(root):
    base = upstream_base(root)
    files = set()
    if base:
        for args in (('diff', '--name-only', f'{base}..HEAD'),
                     ('diff', '--name-only', base)):
            code, out, _ = git(root, *args)
            if code == 0:
                files.update(x for x in out.splitlines() if x.strip())
    else:
        code, out, _ = git(root, 'diff', '--name-only', 'HEAD')
        if code == 0:
            files.update(x for x in out.splitlines() if x.strip())
    for args in (('diff', '--cached', '--name-only'),
                 ('ls-files', '--others', '--exclude-standard')):
        code, out, _ = git(root, *args)
        if code == 0:
            files.update(x for x in out.splitlines() if x.strip())
    return sorted(files), base


def is_test_file(path, globs):
    p = path.replace('\\', '/')
    name = Path(p).name
    return (any(g in p for g in globs)
            or name.startswith('test_') or name.endswith('_test.py')
            or '.test.' in name or '.spec.' in name)


def test_edit_violations(root, changed, base, globs):
    bad = []
    for f in changed:
        if not is_test_file(f, globs):
            continue
        diffs = []
        if base:
            diffs.append(git(root, 'diff', '-U0', f'{base}..HEAD', '--', f)[1])
        diffs.append(git(root, 'diff', '-U0', '--', f)[1])
        diffs.append(git(root, 'diff', '-U0', '--cached', '--', f)[1])
        for d in diffs:
            for line in d.splitlines():
                if line.startswith('-') and not line.startswith('---') and ASSERT_RE.search(line):
                    bad.append(f'{f}: 删除/修改断言 -> {line[:160]}')
                    break
        st = git(root, 'status', '--porcelain', '--', f)[1]
        if st.startswith('D '):
            bad.append(f'{f}: 测试文件被删除')
    return sorted(set(bad))


def find_affected(root, changed, globs):
    stems = set()
    for f in changed:
        if is_test_file(f, globs):
            continue
        name = Path(f).name
        stem = re.sub(r'\.[^.]+$', '', name)
        if stem and not stem.startswith('__'):
            stems.add(stem)
    if not stems:
        return []
    out = []
    rootp = Path(root)
    for p in rootp.rglob('*'):
        if not p.is_file():
            continue
        rel = str(p.relative_to(rootp))
        if any(part in SKIP_DIRS for part in Path(rel).parts):
            continue
        if is_test_file(rel, globs) and any(s in p.name for s in stems):
            out.append(rel)
    return sorted(set(out))[:50]


def build_test_cmd(cmd, tests):
    if not tests:
        return cmd
    if 'pytest' in cmd:
        return cmd + ' ' + ' '.join(shlex.quote(t) for t in tests)
    if 'jest' in cmd or 'npm test' in cmd:
        return cmd + ' --runTestsByPath ' + ' '.join(shlex.quote(t) for t in tests)
    return cmd


def check_docs_file(path, root):
    issues = []
    text = path.read_text(encoding='utf-8', errors='replace')
    lines = text.splitlines()
    today = dt.date.today()
    for i, line in enumerate(lines, 1):
        for m in re.finditer(r'!?\[[^\]]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)', line):
            target = m.group(1).strip().strip('<>')
            if (target.startswith(('#', 'http://', 'https://', 'mailto:', 'tel:',
                                   'data:', 'javascript:')) or '{' in target or '$' in target):
                continue
            clean = unquote(target.split('#', 1)[0].split('?', 1)[0])
            if not clean:
                continue
            dest = Path(clean) if clean.startswith('/') else path.parent / clean
            if clean.startswith('/'):
                dest = Path(root) / clean.lstrip('/')
            if not dest.exists():
                issues.append(f'{path.relative_to(root)}:{i}: 断链 {target}')
        if re.search(r'(?i)(截至|有效期|截止|到期|失效|expires|valid until|deadline|due)', line):
            for m in DATE_RE.finditer(line):
                try:
                    d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                except ValueError:
                    continue
                if d < today:
                    issues.append(f'{path.relative_to(root)}:{i}: 过期日期 {m.group(0)}')
        for rx in SECRET_RES:
            for m in rx.finditer(line):
                val = m.group(0)
                if SECRET_PLACEHOLDER.search(val):
                    continue
                issues.append(f'{path.relative_to(root)}:{i}: 疑似密钥 {val[:80]}')
    return issues


def iter_docs(root, globs, changed=None):
    rootp = Path(root)
    if changed is not None:
        return [rootp / f for f in changed
                if f.endswith('.md') and (rootp / f).is_file()]
    out = []
    for p in rootp.rglob('*.md'):
        rel = str(p.relative_to(rootp))
        if any(part in SKIP_DIRS for part in Path(rel).parts):
            continue
        out.append(p)
    return sorted(out)


def docs_main(argv):
    ap = argparse.ArgumentParser(prog='gate.py docs')
    ap.add_argument('--root', default='.')
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--changed', action='store_true')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    root = repo_root(a.root)
    cfg, err = load_config(root)
    if err:
        jprint({'ok': False, 'code': RULE, 'reason': err})
        return RULE
    globs = cfg.get('docs_globs') or ['*.md']
    changed = None
    if a.changed and not a.all:
        changed, _ = changed_files(root)
    files = iter_docs(root, globs, changed)
    issues = []
    for p in files:
        issues.extend(check_docs_file(p, root))
    if a.json:
        jprint({'ok': not issues, 'code': OK if not issues else FAIL,
                'scanned': [str(p.relative_to(root)) for p in files],
                'issues': issues})
    else:
        print(f'docs_check: {len(files)} files, {len(issues)} issues')
        for x in issues:
            print('  - ' + x)
    return OK if not issues else FAIL


def pre_push_main(argv):
    code = _pre_push_main_impl(argv)
    try:
        root = repo_root(_root_from_argv(argv))
        d = Path(root) / '.git' / 'delivery-gate'
        d.mkdir(parents=True, exist_ok=True)
        event = {
            'ts': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'),
            'code': code,
            'branch': git(root, 'rev-parse', '--abbrev-ref', 'HEAD')[1].strip(),
            'head': git(root, 'rev-parse', '--short', 'HEAD')[1].strip(),
        }
        with open(d / 'events.jsonl', 'a', encoding='utf-8') as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + '\n')
    except Exception:
        pass
    return code


def _root_from_argv(argv):
    for i, a in enumerate(argv):
        if a == '--root' and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith('--root='):
            return a.split('=', 1)[1]
    return '.'


def _pre_push_main_impl(argv):
    ap = argparse.ArgumentParser(prog='gate.py pre-push')
    ap.add_argument('--root', default='.')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--no-hook-check', action='store_true')
    a = ap.parse_args(argv)
    root = repo_root(a.root)
    cfg, err = load_config(root)
    if err:
        eprint(err)
        jprint({'ok': False, 'code': RULE, 'reason': err})
        return RULE
    result = {'ok': True, 'code': OK, 'root': root, 'checks': {}, 'issues': []}

    if not a.no_hook_check:
        hooks = git(root, 'config', '--get', 'core.hooksPath')[1]
        if hooks != '.githooks' or not (Path(root) / '.githooks' / 'pre-push').exists():
            result.update(ok=False, code=RULE,
                          issues=['pre-push hook 未安装或 core.hooksPath 不是 .githooks'])
            jprint(result)
            return RULE

    changed, base = changed_files(root)
    result['checks']['changed'] = changed
    result['checks']['base'] = base

    bad = test_edit_violations(root, changed, base,
                               cfg.get('test_globs') or [])
    result['checks']['test_edits'] = bad
    if bad and os.environ.get('DELIVERY_ALLOW_TEST_EDIT') != '1':
        result.update(ok=False, code=RULE, issues=bad)
        jprint(result)
        return RULE

    if not cfg.get('skip_docs'):
        docs = iter_docs(root, cfg.get('docs_globs') or ['*.md'], changed)
        doc_issues = []
        for p in docs:
            doc_issues.extend(check_docs_file(p, root))
        result['checks']['docs'] = doc_issues
        if doc_issues:
            result.update(ok=False, code=FAIL, issues=result['issues'] + doc_issues)

    dcf = cfg.get('delivery_check_file')
    dcc = cfg.get('delivery_check_cmd')
    if dcc:
        r = run(dcc, root, 30)
        result['checks']['delivery_check_cmd'] = dcc
        result['checks']['delivery_check_exit'] = r['code']
        if r['timeout'] or r['code'] == UNKNOWN:
            msg = 'delivery_check 回读超时/结果未知'
            result.update(ok=False, code=UNKNOWN, issues=result['issues'] + [msg])
        elif r['code'] != 0:
            msg = f'delivery_check 未核或回读失败（exit={r["code"]}）'
            result.update(ok=False, code=RULE, issues=result['issues'] + [msg])
        else:
            result['checks']['delivery_check'] = 'ok (platform readback)'
    elif dcf:
        p = Path(root) / dcf
        body = p.read_text(encoding='utf-8', errors='replace').strip() if p.exists() else ''
        if not body or 'pending' in body.lower() or '未核' in body:
            msg = f'delivery_check 未核：{dcf}'
            result['checks']['delivery_check'] = msg
            result.update(ok=False, code=RULE, issues=result['issues'] + [msg])
        else:
            result['checks']['delivery_check'] = 'ok'
    else:
        result['checks']['delivery_check'] = 'skipped (no delivery_check_file/cmd)'

    if not cfg.get('skip_tests') and cfg.get('test_cmd'):
        tests = find_affected(root, changed, cfg.get('test_globs') or [])
        cmd = build_test_cmd(cfg['test_cmd'], tests)
        result['checks']['test_cmd'] = cmd
        r = run(cmd, root, int(cfg.get('test_timeout') or 900),
                {'DELIVERY_GATE': '1', 'PYTHONPATH': '.'})
        out_path = Path(root) / cfg.get('test_output', 'EVIDENCE/test-output.txt')
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text((r['stdout'] or '') + (r['stderr'] or ''), encoding='utf-8')
        except Exception:
            pass
        result['checks']['test_exit'] = r['code']
        result['checks']['test_timeout'] = r['timeout']
        if r['timeout']:
            result.update(ok=False, code=UNKNOWN,
                          issues=result['issues'] + ['测试超时，结果未知'])
        elif r['code'] != 0:
            if r['code'] == 5 and 'pytest' in cmd:
                result.update(ok=False, code=RULE,
                              issues=result['issues'] + ['pytest 没收集到测试'])
            else:
                result.update(ok=False, code=FAIL,
                              issues=result['issues'] + [f'测试失败，exit={r["code"]}'])
    elif cfg.get('allow_no_tests'):
        result['checks']['tests'] = 'skipped (allow_no_tests)'
    else:
        result.update(ok=False, code=RULE,
                      issues=result['issues'] + ['未配置 test_cmd，且未允许无测试'])
    jprint(result)
    return result['code']


def write_main(argv):
    ap = argparse.ArgumentParser(prog='gate.py write')
    ap.add_argument('--label', default='write')
    ap.add_argument('--cmd')
    ap.add_argument('--verify-cmd')
    ap.add_argument('--timeout', type=int, default=120)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('rest', nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd or ' '.join(a.rest).lstrip('- ')
    if not cmd:
        jprint({'ok': False, 'code': RULE, 'reason': '缺 --cmd'})
        return RULE
    r = run(cmd, os.getcwd(), a.timeout)
    out = {'label': a.label, 'cmd': cmd, 'exit': r['code'], 'timeout': r['timeout']}
    if r['timeout']:
        out.update(ok=False, code=UNKNOWN, reason='写操作超时，结果未知；先只读回查')
    elif r['code'] == RULE:
        out.update(ok=False, code=RULE, reason='被规则拦住')
    elif r['code'] != 0:
        out.update(ok=False, code=FAIL, reason='写操作失败，按 exit!=0 判未写')
    else:
        if a.verify_cmd:
            v = run(a.verify_cmd, os.getcwd(), a.timeout)
            out['verify_exit'] = v['code']
            if v['timeout'] or v['code'] != 0:
                out.update(ok=False, code=UNKNOWN,
                           reason='写操作已返回成功，但回读失败/超时；先只读回查')
            else:
                out.update(ok=True, code=OK)
        else:
            out.update(ok=True, code=OK)
    jprint(out)
    return out['code']


def push_main(argv):
    ap = argparse.ArgumentParser(prog='gate.py push')
    ap.add_argument('remote', nargs='?', default='origin')
    ap.add_argument('branch', nargs='?', default=None)
    ap.add_argument('--timeout', type=int, default=180)
    a = ap.parse_args(argv)
    root = repo_root('.')
    branch = a.branch or git(root, 'rev-parse', '--abbrev-ref', 'HEAD')[1]
    code, local, _ = git(root, 'rev-parse', 'HEAD')
    if code != 0:
        jprint({'ok': False, 'code': RULE, 'reason': '无法读本地 HEAD'})
        return RULE
    r = run(f'git push {shlex.quote(a.remote)} {shlex.quote(branch)}',
            root, a.timeout)
    out = {'remote': a.remote, 'branch': branch, 'local': local,
           'push_exit': r['code'], 'timeout': r['timeout']}
    vcode, vout, _ = git(root, 'ls-remote', a.remote, f'refs/heads/{branch}', timeout=60)
    remote_sha = vout.split()[0] if vcode == 0 and vout.split() else ''
    out['remote_sha'] = remote_sha
    out['ls_remote_exit'] = vcode
    if vcode != 0:
        out.update(ok=False, code=UNKNOWN,
                   reason='读不到远端 ref，结果未知；先只读回查')
    elif remote_sha == local:
        out.update(ok=True, code=OK, reason='远端 ref 与本地一致')
    elif r['timeout']:
        out.update(ok=False, code=UNKNOWN,
                   reason='推送超时且远端未更新，结果未知；先只读回查')
    elif r['code'] != 0:
        out.update(ok=False, code=FAIL,
                   reason='推送失败，远端可达且未更新')
    else:
        out.update(ok=False, code=UNKNOWN,
                   reason='推送返回成功但远端 ref 不一致，结果未知')
    jprint(out)
    return out['code']


def main():
    if len(sys.argv) < 2:
        eprint(__doc__)
        return RULE
    cmd, argv = sys.argv[1], sys.argv[2:]
    table = {'pre-push': pre_push_main, 'docs': docs_main,
             'write': write_main, 'push': push_main}
    if cmd not in table:
        eprint(f'未知子命令：{cmd}')
        return RULE
    return table[cmd](argv)


if __name__ == '__main__':
    sys.exit(main())

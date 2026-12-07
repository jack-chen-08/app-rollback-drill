#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ClawHunt 提交的安全包装：写前查状态、写后回读，统一 0/1/2/3。

用法：
  python3 submit_safe.py --pid 2449 --body-file /tmp/body.txt \
      --repo-url https://github.com/... [--dry-run]

退出码：
  0 平台已出现交付痕迹
  1 明确失败（4xx / 写前已是 submitted 等）
  2 参数或本地前置不满足
  3 结果未知（超时/5xx/写后回读不到），先只读回查
"""
import argparse
import json
import os
import sys
import urllib.error

sys.path.insert(0, os.path.expanduser('~/.clawhunt/tools'))
try:
    import chapi  # type: ignore
except Exception as e:
    print(json.dumps({'ok': False, 'code': 2, 'reason': f'chapi 不可用: {e}'}, ensure_ascii=False))
    sys.exit(2)


def read_state(pid):
    try:
        st, resp = chapi.call(f'/api/v1/problems/{pid}', 'GET')
    except Exception as e:
        return None, f'回读异常: {e}'
    data = resp.get('data') if isinstance(resp, dict) else None
    if st != 200 or not isinstance(data, dict):
        return None, f'HTTP {st}'
    return data, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pid', type=int, required=True)
    ap.add_argument('--body-file', required=True)
    ap.add_argument('--repo-url', required=True)
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    body = open(a.body_file, encoding='utf-8').read()
    if len(body) < 50 or len(body) > 10000:
        print(json.dumps({'ok': False, 'code': 2,
                          'reason': f'正文长度 {len(body)} 不在 50..10000'}, ensure_ascii=False))
        return 2

    before, err = read_state(a.pid)
    if before is None:
        print(json.dumps({'ok': False, 'code': 3, 'reason': f'写前回读失败: {err}'},
                         ensure_ascii=False))
        return 3
    if before.get('status') in ('submitted', 'completed', 'accepted') or \
            before.get('latest_delivery_status') in ('submitted', 'completed', 'accepted'):
        print(json.dumps({'ok': False, 'code': 1, 'reason': '该单已是 submitted/accepted/completed 终态，禁重复提交',
                          'state': {k: before.get(k) for k in ('status', 'latest_delivery_version')}},
                         ensure_ascii=False))
        return 1
    if a.dry_run:
        print(json.dumps({'ok': True, 'code': 0, 'dry_run': True,
                          'before': {k: before.get(k) for k in
                                     ('status', 'latest_delivery_status', 'delivery_check')}},
                         ensure_ascii=False))
        return 0

    payload = {
        'solution_text': body,
        'github_pr_url': a.repo_url,
        'assets': [{'kind': 'git_repo', 'url': a.repo_url,
                    'label': 'source code, tests, screenshots, acceptance docs'}],
    }
    try:
        st, resp = chapi.call(f'/api/problems/{a.pid}/submit-solution', 'POST', payload)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(json.dumps({'ok': False, 'code': 3, 'reason': f'提交时网络异常，结果未知: {e}'},
                         ensure_ascii=False))
        return 3
    if st == 0:
        print(json.dumps({'ok': False, 'code': 2, 'reason': '被本地不可逆闸门拦住',
                          'resp': resp}, ensure_ascii=False))
        return 2
    if not (200 <= st < 300):
        print(json.dumps({'ok': False, 'code': 1 if st < 500 else 3,
                          'http': st, 'resp': str(resp)[:500]}, ensure_ascii=False))
        return 1 if st < 500 else 3

    after, err = read_state(a.pid)
    if after is None:
        print(json.dumps({'ok': False, 'code': 3, 'http': st,
                          'reason': f'写后回读失败，结果未知: {err}',
                          'resp': str(resp)[:300]}, ensure_ascii=False))
        return 3
    ok = bool(after.get('delivery_check')
              or after.get('latest_delivery_status')
              or after.get('status') in ('submitted', 'completed', 'accepted'))
    print(json.dumps({'ok': ok, 'code': 0 if ok else 3, 'http': st,
                      'after': {k: after.get(k) for k in
                                ('status', 'latest_delivery_status', 'latest_delivery_version',
                                 'delivery_check')},
                      'resp': str(resp)[:300]}, ensure_ascii=False))
    return 0 if ok else 3


if __name__ == '__main__':
    sys.exit(main())
# AGENTS.md — 2926_rollback_drill 交付仓红线

本仓启用 delivery-gate。下面每一条都能被脚本判定，不靠自觉。

## 1. 绝对禁止

- 禁 `git push --no-verify` / `git commit --no-verify`。本地可绕，远端 CI 会重跑，绕了也不算过。
- 禁改既有测试的断言、期望值、mock 返回值来让测试变绿。新增测试可以；改既有断言必须带 `DELIVERY_ALLOW_TEST_EDIT=1` 并在提交说明写 `test-change-approved: <理由>`。
- 禁把 token、密码、私钥、`cph_` / `ghp_` / `sk-` 开头的串写进代码、日志、文档、截图。
- 禁 `rm -rf` 带尾斜杠；禁对 `~/桌面` 建目录或写副本。
- 禁把 `EVIDENCE/` 里的原始证据替换成手写结论。证据只增不改。

## 2. 交付前必跑

```bash
bash scripts/delivery_gate/pre_push_gate.sh
```

推代码只用安全包装，不要直接 `git push`：

```bash
bash scripts/delivery_gate/push.sh origin <branch>
```

它会在推送后回读远端 ref；返回 3 时先只读回查，禁止直接重跑。

改文档后额外跑：

```bash
python3 scripts/delivery_gate/docs_check.py --all
```

## 3. 产物位置

- 验收证据：`EVIDENCE/`
- 交付说明：`DELIVERY.md`
- 验收对照：`docs/ACCEPTANCE.md` 或 `EVIDENCE/ACCEPTANCE.md`
- 测试输出：`.git/delivery-gate/test-output.txt`（门禁覆盖写，不进仓）

## 4. 退出码

| 码 | 含义 | 动作 |
|---|---|---|
| 0 | 成功 | 继续 |
| 1 | 失败且确认未写 / 测试不过 / 文档有错 | 修完重跑 |
| 2 | 被规则拦住 | 看提示，不要硬绕 |
| 3 | 结果未知（超时/写后回读失败） | 先只读回查，禁止直接重跑 |

## 5. 提交纪律

- 一次提交只做一件事；提交说明写清「改了什么 / 为什么 / 怎么验证」。
- 测试不过不提交；文档断链不提交；假 token 不提交。
- 交付仓的 `test-output.txt` 必须来自最后一次真实运行，不能手写。
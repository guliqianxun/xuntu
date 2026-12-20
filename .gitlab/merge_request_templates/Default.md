Closes #

## Summary

<!-- 按模块列：接口、后端逻辑、界面、文档。用户能看到的变化写在前面。 -->

## User-facing changes

<!-- 一句话，同时写进 CHANGELOG.md 的「未发布」。没有就写「无」。 -->

## Breaking changes

<!-- 与旧版不兼容的地方（数据目录、迁移包、接口、配置），以及升级时要做什么。已有会话记录、/api/agent/* 接口和迁移包格式必须保持兼容。没有就写「无」。 -->

## Deviations from the issue

<!-- 和 issue 设计不一致的地方逐条写，每条附理由。没有就写「无」。 -->

## Notes for reviewers

<!-- 希望重点看哪里、哪些地方拿不准、怎样最快看到改动。没有就写「无」。 -->

## Evidence

<!-- 证据都要来自下面这个 head；之后有新提交会影响的，重取并更新。 -->

### Version

`<branch>` @ `<short sha>`, pipeline: <!-- 流水线链接 -->

### Steps to reproduce

```bash
# 从干净 checkout 开始；环境变量只写名字，不写值
git checkout <sha>
uv sync --frozen && (cd apps/web && npm ci)
<运行改动的命令>
```

### Acceptance criteria

<!-- Before：改动前这个用例失败的输出；After：改动后通过的输出；Evidence：真实运行的日志、数据行或截图。 -->

| #   | Test          | Before | After | Evidence |
| --- | ------------- | ------ | ----- | -------- |
| S1  | `<test name>` |        |       |          |

### Test results

```text
$ uv run --frozen pytest -q            # <short sha>
$ uv run --frozen ruff check .
$ uv run --frozen mypy
$ cd apps/web && npm run format && npm run check
```

### Screenshots

<!-- 有界面改动时填 1440 和 390 两个宽度的改动前后截图；没有就写「不适用」。 -->

### Failure cases

| Scenario | How | Result |
| -------- | --- | ------ |
|          |     |        |

## Review summary

<!-- 评审熔断规则：仅阻断性缺陷（数据安全、并发竞态、回归破坏、验收未达标）卡合入；非阻断建议记入 Unresolved 或拆新 issue。累计 3 轮仍未通过时停止第 4 轮原地修补，在此汇总复盘、准备新 issue 并向上向维护者汇报决策。 -->

- Reviewer: <!-- 评审人或评审代理（含版本） -->
- Rounds: <!-- 共 N 轮（上限 3 轮），最后一轮针对的 sha -->
- Verdict: <!-- 通过 / 不通过 / 3轮熔断待决策 -->
- Unresolved: <!-- minor × k（理由见第 N 轮评论；后续 issue）。3 轮熔断时写明反复卡点根因、备选路线与新 issue 链接。没有就写「无」。 -->
- Review links: <!-- 每轮评审评论的链接 -->

## Not verified

- <!-- 没跑的内容：原因，后续 issue。没有就写「无」。 -->

## Checklist

- [ ] 「Test results」里的四条命令全绿，MR 流水线通过
- [ ] 新增或改动的中文文案已补英文、日文译文
- [ ] 用户可见的变化已写进 CHANGELOG.md
- [ ] 文档与行为一致
- [ ] 没有提交 `.env`、`compose.override.yaml`、`.credentials.json`、其他密钥或本地 SQLite / PDF 数据

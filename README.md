# quant-research

[中文](#中文) · [English](#english)

## 中文

**这是一个基于合成数据的离线量化研究项目。** 它用 Python 演示单标的多头或空仓动量策略。训练段用于估计阈值，验证段用于选参，参数冻结后才读取保留段。验证段和保留段各跳过首根 bar。信号使用历史收盘价，订单在下一根开盘成交，佣金和滑点计入账本，权益按收盘价估值。

合成价格序列含预设的正自相关。示例用于复现研究流程，无法证明真实市场中的超额收益或实盘可成交性。独立引擎逐事件对账仍待验证。

### 快速开始

需要 Python 3.9+、Git，以及支持进程组和文件锁的 POSIX 环境，例如 macOS 或 Linux。克隆仓库后，以下测试可离线运行，无需 Docker、第三方 Python 包、行情 API 或券商凭据。

```sh
git clone https://github.com/Yang26789/quant-research.git
cd quant-research
python3 -B -m unittest -v
```

### 最小复现

在仓库根目录运行两个固定夹具：

```sh
python3 -B -m unittest -v \
  test_research.ModelTests.test_golden_round_trip \
  test_acceptance.BoundaryAcceptanceTests.test_first_validation_bar_is_361_and_fit_stops_before_embargo
```

预期输出为两项测试通过并显示 `OK`。第一个夹具在恒定合成价格下买入再卖出 50 股，核对成交价、费用和期末权益。初始现金为 10,000 美元，按单边 4 bp 佣金和 3 bp 滑点计算，期末权益应为 **9,993 美元**，持仓为 0。第二个夹具确认阈值拟合仅使用 bar 0–359，验证评分从 bar 361 开始。两个夹具均不会消耗研究预算。

### 可选：运行隔离研究

正式候选计算需要可访问本地 Unix socket 的 Docker 守护进程，以及 [worker_backend.py](worker_backend.py) 中按摘要固定的 Python 镜像已在本地可用。先用合成标记文件验收 worker 的文件访问、网络限制、并发和超时清理：

```sh
QUANT_RESEARCH_DOCKER=1 python3 -B research.py --verify-isolation
```

验收通过后，若要运行新实验，先在 [hypothesis.json](hypothesis.json) 中预登记并提交未使用的合成种子，再运行 `QUANT_RESEARCH_DOCKER=1 python3 -B research.py`。[baseline.json](baseline.json) 记录一次历史尝试，默认种子会被去重拒绝。每个本地主检出最多三次尝试，包含基线的一次。产物写入本地 `runs/`。

### 许可

项目自有代码使用 [MIT](LICENSE)。seccomp 配置按 Apache 2.0 发布，来源和改动见[第三方声明](THIRD_PARTY_NOTICES.md)。

## English

**This is an offline quantitative research project built on synthetic data.** It uses Python to demonstrate a single-asset long-or-flat momentum strategy. The training segment estimates the threshold, the validation segment selects parameters, and the holdout is read after selection is frozen. Validation and holdout each skip their first bar. Orders use past closing prices for signals and execute at the next open, with commissions and slippage charged and equity marked at the close.

The synthetic prices have positive autocorrelation by design. The examples reproduce a research workflow. They cannot establish real-market alpha or live execution feasibility. Independent engine reconciliation remains unverified.

### Quick start

Use Python 3.9+, Git, and a POSIX environment with process groups and file locks, such as macOS or Linux. After cloning, these tests run offline without Docker, third-party Python packages, market-data APIs, or broker credentials.

```sh
git clone https://github.com/Yang26789/quant-research.git
cd quant-research
python3 -B -m unittest -v
```

### Minimal reproduction

From the repository root, run two fixed fixtures:

```sh
python3 -B -m unittest -v \
  test_research.ModelTests.test_golden_round_trip \
  test_acceptance.BoundaryAcceptanceTests.test_first_validation_bar_is_361_and_fit_stops_before_embargo
```

Expect two passing tests and `OK`. The first fixture buys and sells 50 shares at a constant synthetic reference price, checking fills, fees, and closing equity. With USD 10,000 in starting cash, 4 bp of commission per side, and 3 bp of slippage per side, it finishes with **USD 9,993** in equity and no position. The second fixture checks that fitting uses only bars 0–359 and validation scoring starts at bar 361. Neither fixture consumes a research attempt.

### Optional: run isolated research

Candidate execution requires a local Docker daemon reachable over a Unix socket and the digest-pinned Python image in [worker_backend.py](worker_backend.py) already available locally. First verify worker file access, network restrictions, concurrency, and timeout cleanup using synthetic sentinel files:

```sh
QUANT_RESEARCH_DOCKER=1 python3 -B research.py --verify-isolation
```

After isolation passes, preregister and commit an unused synthetic seed in [hypothesis.json](hypothesis.json) before running `QUANT_RESEARCH_DOCKER=1 python3 -B research.py` for a new experiment. [baseline.json](baseline.json) records a historical attempt, so the default seed is rejected as a duplicate. Each primary local checkout allows three attempts, including the baseline. Outputs are written to the local `runs/` directory.

### License

The project’s original code is [MIT-licensed](LICENSE). The seccomp profile is distributed under Apache 2.0. See the [third-party notices](THIRD_PARTY_NOTICES.md) for its source and modifications.

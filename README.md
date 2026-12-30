# 离线合成数据量化研究

用离线合成开收盘数据演示单标的、多头或空仓动量策略。阈值仅由 360 根训练数据估计，随后从两个窗口中按验证净收益选优。验证段和保留段各跳过首根 bar，选择冻结后才读取保留段。订单在下一根开盘成交，计入佣金和滑点，权益按收盘盯市。

合成数据含预设正自相关，不能证明真实市场 alpha 或实盘可成交性。独立引擎逐事件对账待验证。

## 本地验证

需要 Python 3.9 或更新版本、Git 和支持进程组及文件锁的 POSIX 环境。单元测试和合成夹具不需要安装第三方 Python 包，也不启动 Docker。

```sh
python3 -B -m unittest -v
```

`baseline.json` 只保存一次历史合成尝试的实验指纹、数据键和状态。默认示例种子已经使用，正式入口应拒绝重复运行。曾使用的合成数据不能作为新盲测。尝试预算为每个本地主检出最多三次，含基线的一次。

## 隔离验收

候选计算需要可访问本地 Unix socket 的 Docker 守护进程，以及 `worker_backend.py` 中指定摘要的 Python 镜像已在本地可用。worker 禁止网络，以非 root 运行，并通过 stdin 接收开发段。隔离验收使用合成标记文件检查文件访问、容器网络、并发上限及超时清理。

```sh
QUANT_RESEARCH_DOCKER=1 python3 -B research.py --verify-isolation
```

只有在隔离验收通过且新合成协议已在 `hypothesis.json` 中提交后，才用 `QUANT_RESEARCH_DOCKER=1 python3 -B research.py` 运行正式研究。运行产物输出到本地 `runs/`，按默认 Git 忽略规则保留在本地。

## 许可

项目自有代码使用 [MIT](LICENSE)。seccomp 配置的来源及 Apache 2.0 许可见[第三方声明](THIRD_PARTY_NOTICES.md)。

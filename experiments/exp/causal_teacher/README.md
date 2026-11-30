# 第二轮因果动作后果预测器

采用场景组的 semantic-asof/2。每域 20 ms 一次，RAN/承载/核心延迟 5/12/25 ms，TTL 60 ms。压缩对照每域每帧应用层 16 B，总计 19.2 kbit/s。全量精度输入以及读取该输入的解析 GCC 是非压缩参考。固定八个绝对动作，在决策时生效并保持 500 ms。业务按发包归组，排空至 4 s。

只将投影后的 `model_input` 送入策略。它含当前执行态、业务意图和三个域最新已到达状态及相对年龄。域上报信封、发送与到达绝对时钟、场景、种子和未来计划留在封装外。选择时使用控制 20 ms/99% 的测量监督和相同动作物理掩码，预测为可行的候选按首轮冻结的均衡、视频优先、共享无线优先效用排序。域缺失、过期或预测候选集为空时保持生效配置，独立审计该分支的实测 SLA 与资源。

将本目录上层加入 Python 搜索路径后可调用。

    from causal_teacher.policy import FrozenPredictor
    from causal_teacher.evaluate import load_frozen
    model = load_frozen(model_directory)
    scores = model.predict(model_input)
    decision = model.select(model_input, "balanced")

候选评分返回标准化 KPI、可行分数及可行布尔值。核心输入只用上一个 100 ms 报告窗口。轨迹清单及输入、标签有独立哈希。对正向编码器训练可重用 `candidate_features` 和 `design`，模型权重用 `numpy.load(..., allow_pickle=False)`，冻结文件包含模型和代码哈希。相对年龄和失效规则必须由接入层执行。

开发只用 train/validation，旧 holdout 另生成 regression 导出。数据核验和冻结完成后才运行场景组封存流程。详细盲测结果留在场景的私有目录，教师只发布聚合指标。配对非劣比较以同一轨迹上的实测安全为前提，用轨迹组 bootstrap 判断全量减挑战方法的效用差是否低于预声明的 0.02。

复现步骤见本地第二轮教师报告与版本清单。

# 决策后果驱动的上行通信

采用教师组 causal-outcome-v2 和场景组 semantic-asof/2。20 ms 周期，60 ms 源时间有效期，无线、承载、核心单程传播分别为 5、12、25 ms。每种压缩方法每域实际发送 12 B 帧头和 4 B 载荷，三域合计 19.2 kbit/s。全精度参考为 32.0 kbit/s。动作空间是原八个绝对候选，缺报、过期或无预测可行候选时保持当前配置。预测器只接收已有 active_action、公开 intent 和 latest 的相对年龄及结构化字段。用于 join 的时钟、动作后果、场景和种子留在评分侧。

训练在规则、定点及两种学习方法之间共享数据和教师组冻结的八候选预测器。MLP 与双端 CLIP LoRA 先热身重建，再训练假可行加权 BCE、结果 Huber 和首轮三种偏好的组内排序损失。发报用硬二值码字及直通梯度，冻结预测器对解码字段的梯度采用二点同时扰动估计，其参数保持固定。部署候选根据开发验证的最终违约、假可行数、平均遗憾依次排序。既有留出仅作回归，新增独立盲测的五种方法都先冻结代码、权重和配置。

## A100 训练与离线

从独立工作树运行。教师代码由冻结清单核验，取与 `frozen-v2-final` 匹配的源文件。所有输出路径均为新路径。

~~~bash
root=/media/a100/data/zbw
cd "$root/nasctime-semantic-consequence-20261130/experiments/exp"
export PYTHONPATH="$root/nasctime-semantic-teacher-20261130/experiments/exp"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 CUDA_VISIBLE_DEVICES=0
teacher="$root/semantic-teacher-results-20261130"
data="$teacher/development-v2-final"
predictor="$teacher/frozen-v2-final"
py=/home/a100/anaconda3/envs/minimind/bin/python
base=/home/a100/lrs/TURBO-DDCM/models/FLUX.1-dev/text_encoder
out=$(mktemp -d "$root/consequence-repeat.XXXXXXXX")
"$py" -B -m consequence_uplink.fit mlp "$data" "$predictor" "$out/mlp" \
    --device cpu --epochs 85 --warmup 30 --lr .003
"$py" -B -m consequence_uplink.fit lora "$data" "$predictor" "$out/lora" \
    --base "$base" --epochs 48 --warmup 16
"$py" -B -m consequence_uplink.evaluate "$data" "$predictor" "$out" "$out/eval-dev"
"$py" -B -m consequence_uplink.evaluate "$teacher/regression-v2-final" "$predictor" \
    "$out" "$out/eval-regression" --split regression
python3 -B -m consequence_uplink.freeze_bundles "$PWD" "$PYTHONPATH" "$predictor" \
    "$out" "$out/eval-dev/metrics.json" "$out/locked"
~~~

闭环模式 `zero` 将处理时间设为零，`inject` 逐次注入实测编码、解码、预测时间，并加使用全量零处理组实测执行中位数的固定执行延时。各域发送侧分别排队，接收端按到达顺序串行解码。重新解码的源有效期始终保留。选出的执行动作在原 Simu5G 模块中实际调度在生效时刻，早于过期时刻才可提交。每个实际改变保持 500 ms。代码和日志分别记录跨步、迟到和过期、保持的原因及执行回读。

~~~bash
repo="$root/nasctime-semantic-consequence-20261130"
sim="$root/simu5g17-qfi.nJ2rCJ/Simu5G-qos"
cd "$repo"
DL_DISCIPLINE=PF BUILD_GCC_ONLY=1 TARGET_UE=0 bash experiments/exp/dual_ue/run.sh \
    "$sim" "$root/nasctime" "$out/build"
for method in full rule fixed mlp lora; do
    for phase in zero inject; do
        bash experiments/exp/consequence_uplink/live.sh "$sim" "$root/nasctime" "$out/build" \
            "$predictor" "$out" "$out/live-$method-$phase" "$py" "$method" "$phase" 9555
    done
done
(cd experiments/exp && "$py" -B -m consequence_uplink.audit_live "$out") > "$out/live-summary.json"
~~~

`9555` ns 是本轮全量零处理组的执行器采样中位数。重做标定时只从 `routes.jsonl` 的 applied 回执取得 `executor_wall_ns` 样本。接收窗口及端侧 SLA 使用按发送时刻归组的 [400,900) ms。连续运行和盲测固定前缀的 500 ms 动作分支分别计分。

最终盲测由具有场景私有评价目录访问权的操作者运行 `consequence_uplink.blind_eval`，参数为冻结方法目录、官方私有运行目录和一个新汇总路径。需在 PYTHONPATH 包含对应场景组及教师组代码。脚本校验所有方法的 SHA-256 锁，先固定五种方法对所有请求的动作，再读取动作分叉结果，只共享聚合指标。组 bootstrap 沿用教师实现。开发/回归结果、冻结清单和盲测聚合位于 A100 `/media/a100/data/zbw/semantic-consequence-results-20261130`。

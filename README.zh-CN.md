# RK Edge Doctor

![RK Edge Doctor](assets/banner.png)

面向 Rockchip 板卡的离线体检工具，先支持 RK3588/RK3588S。用于检查 NPU
设备缺失、驱动不可读、内存不足和温度过高等问题。`board` 体检与（v0.2 起）
`model` 模型诊断（CPU 回退检测）均已实现，运行仅需 Python 3.9+ 标准库，
无第三方运行依赖。

在仓库根目录直接运行，不需要安装包：

```sh
PYTHONPATH=src python3 -m rkdoctor board --json examples/report.json --html examples/report.html
```

完全离线，无遥测、注册、license 校验，不包含 Rockchip 专有二进制或库。
读不到的来源记为 skip 并说明原因；无法识别的版本记为 unknown。

已附上本机真实运行的 [x86 JSON](examples/sample-report-x86.json)、
[x86 HTML](examples/sample-report-x86.html)、
[RK3588 假树 HTML](examples/sample-report-rk3588-fixture.html)，以及一台
**真实 RK3588 板卡**（Ubuntu 22.04、内核 6.1、rknpu 驱动 0.9.8，16 项检查
全部通过）的报告：[JSON](examples/sample-report-rk3588-rk2.json) /
[HTML](examples/sample-report-rk3588-rk2.html)。
[English README](README.md)

## 使用方式

```sh
PYTHONPATH=src python3 -m rkdoctor --version
PYTHONPATH=src python3 -m rkdoctor board
PYTHONPATH=src python3 -m rkdoctor board --root tests/fixtures/fake_rk3588 --html examples/fixture.html
PYTHONPATH=src python3 -m rkdoctor model model.rknn --json model-report.json --html model-report.html
PYTHONPATH=src python3 -m rkdoctor rtsp rtsp://user:pass@192.0.2.10:554/stream --duration 15 --json rtsp-report.json --html rtsp-report.html
```

可选安装：`python3 -m pip install .`，安装后使用 `rkdoctor` 命令。
离线安装需要本地已有 setuptools 构建后端；源码运行不需要安装任何包。
输出文件的父目录需要事先存在。

`board` 完成报告返回 0，即使 verdict 为 CRITICAL；自动验收应读取 JSON
中的 verdict。写报告失败返回 1，参数错误返回 2。`model` 只要生成了报告就
返回 0（包括 librknnrt 不可用时的 UNKNOWN 报告），文件缺失等用法错误返回 2。
`rtsp` 只要生成了报告就返回 0（包括流打不开时的 BROKEN 报告），非 rtsp:// 地址等用法错误返回 2。

`board --share PATH` 生成可对外分享的脱敏包：先对报告脱敏（hostname
替换为占位符、RTSP 密码遮蔽），再自检确认输出中不含任何收集到的
敏感值，通过后才把 JSON 与 HTML 报告打包成一个 zip 写到 PATH。

其余报告命令同样接受 `--share PATH`，语义一致：先脱敏、再自检、
最后打包；若某个收集到的敏感值在脱敏后仍残留，命令直接失败、不写
zip。`model` 与 `convert verify` 遮蔽 hostname、本机路径与 RTSP
密码；`rtsp` 遮蔽 hostname 与 RTSP 密码；`convert check` 遮蔽
hostname。

`--root DIR` 将 `/proc`、`/sys`、`/dev`、`/etc` 的探测重定向到 DIR；
`/usr`、`/lib` 中的运行库搜索也重定向，不调用开发机的 ldconfig。
允许快照根目录内部的相对软链接；越过根目录的链接会跳过，打包快照时请带上实际目标文件。

`uname`、hostname、Python 模块检查仍反映执行工具的主机；磁盘统计反映 DIR
所在文件系统，默认是 `/`，不能据此推断原板卡磁盘容量。因此在 x86 上跑
RK3588 假树时，架构检查仍然 warn；测试会替换这些实时值来验证确定性 verdict。

## 导出到 rk-bench（`export-bench`）

`rkdoctor export-bench REPORT` 把一份 schema 1 的 model 报告（由
`model` 或 `convert verify` 写出）转换成一条 rk-bench 榜单条目
（schema 2 JSON），默认输出到 stdout，也可用 `--out PATH` 写文件：

```sh
PYTHONPATH=src python3 -m rkdoctor export-bench model-report.json \
  --task detect --variant "" --precision FP \
  --source-name "Model source name" --source-url https://example.com/model-source
```

它只做转换与导出，绝不把条目合入 rk-bench 的榜单——是否合入是
工具之外另行做的决定。

model 报告里没有记录条目的 task、variant、precision 与来源，必须
显式给出：`--task`、`--variant`（可以是空字符串，但必须给）、
`--precision`、`--source-name`、`--source-url` 均为必填，缺任何
一个都会报错（返回 2），不猜测。可选参数：`--model`（默认取模型
文件名去掉扩展名）、`--board-label`（默认取 SoC id）、
`--submitter`（记入条目的 provenance）。

协议按实测原样记录：doctor 是单 session（默认 warmup 3 + 20
runs），不是 rk-bench 的冻结协议（3 sessions、warmup 10 + 50
runs、PERF_RUN 计时）；条目带真实协议并附一条说明注明这一点，
rk-bench 在加入这类条目时会给出协议不一致警告。hostname 与运行库
路径不会进入条目。provenance 记录 `origin: first_party`、提交者，
以及报告文件原始字节的 SHA-256，条目可据此溯源到原始报告。

## 检查项

| 稳定 ID | 检查内容与阈值 |
| --- | --- |
| `soc` | device-tree 中的型号和 compatible；非 RK 为 warn |
| `os` | 发行版与实际架构；非 aarch64 为 warn |
| `kernel` | 实际内核版本，仅记录 |
| `cpu` | 核数、按 cluster 分组的当前频率 |
| `memory` | 总量/可用量；可用 <10% 为 warn |
| `disk` | 剩余 <10% 为 warn，<5% 为 fail |
| `npu_device` | `/dev/rknpu*` 或驱动证据（部分 BSP 仅经 DRM render 节点暴露 NPU）；RK 上两者皆缺失为 fail，非 RK 缺失为 skip |
| `npu_driver` | debugfs 驱动版本；不可读为 skip，提示 sudo 重跑 |
| `npu_load` | NPU 各核负载；不可读为 skip |
| `npu_freq` | 当前频率和 governor；省电 governor 不警告 |
| `rknn_runtime` | librknnrt.so 存在性与可识别版本；缺失为 warn |
| `thermal` | 任一区 >=75°C 为 warn，>=85°C 为 fail |
| `mpp` | `/dev/mpp_service`；缺失为 warn，视频场景才需要 |
| `rga` | `/dev/rga`；缺失为 warn |
| `video_devices` | `/dev/video*` 数量；无设备为 skip |
| `python_env` | Python 及 rknnlite/cv2 存在性、版本 |

有 fail → CRITICAL；否则有 warn → ATTENTION；否则 HEALTHY。
非 RK 由 soc 的 warn 表达，不改变 verdict 字符串。skip 表示证据不全，
不能把包含 skip 的 HEALTHY 当作所有硬件都已验收。

报告包含工具版本、带时区时间、hostname、SoC、发行版和内核，不采集板卡序列号。
HTML 是内联 CSS 的单文件，无外部资源或 JavaScript。逐项说明见 [docs/checks.zh-CN.md](docs/checks.zh-CN.md)。

## 兼容矩阵

在真机上用 rk-edge-doctor 0.4.0 跑完的 `board` 全量检查。「来源」列
标明每一行是谁跑的——第三方厂商报告是厂商自家团队的独立实测，
不是本方实测。

| 板卡 | SoC | 来源 | 结果 | 备注 |
| --- | --- | --- | --- | --- |
| RK3588（rk2） | RK3588 | 本方实测（本项目） | 16/16 项检查 HEALTHY | Ubuntu 22.04、内核 6.1、rknpu 驱动 0.9.8。报告：[JSON](examples/sample-report-rk3588-rk2.json) / [HTML](examples/sample-report-rk3588-rk2.html) |
| ArmSoM CM7s | RK3588S | 第三方——ArmSoM，由 Jackson 提交（[issue #7](https://github.com/anguoyang/rk-edge-doctor/issues/7)） | 16/16 项检查 HEALTHY（sudo 运行） | 普通用户运行：14 通过 + 2 跳过——`npu_driver` 与 `npu_load` 需要 root 权限读 `/sys/kernel/debug`，sudo 下均通过。完整报告（含原始输出）见链接的 issue |
| ArmSoM CM5 | RK3576 | 第三方——ArmSoM，由 Jackson 提交（[issue #7 评论](https://github.com/anguoyang/rk-edge-doctor/issues/7#issuecomment-6651577983)） | 16/16 项检查 HEALTHY（sudo 运行） | 普通用户运行：14 通过 + 2 跳过，原因同 CM7s。仓内副本：[JSON](examples/sample-report-rk3576-armsom-cm5.json) / [HTML](examples/sample-report-rk3576-armsom-cm5.html) |

## 开发与测试

本地已有 pytest 时运行：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q
```

同一套测试也可用标准库执行：

```sh
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

三棵假树位于 `tests/fixtures/`；device-tree 使用实际 NUL 分隔，名为
`librknnrt.so` 的 fixture 是文本文件，不是二进制库。CI 在 Python 3.9/3.12 上运行 pytest。

## 路线图

- v0.1：board 体检与离线报告。
- v0.2：model 诊断——`rkdoctor model` 经系统 librknnrt 真跑模型
  （无需额外装包），列出 CPU 回退算子、用 runtime 自身计数测 p50/p95 延迟，
  给出 `NPU_ONLY / MIXED / CPU_HEAVY / UNKNOWN` 判定；可选 `--onnx` 在装有
  onnxruntime 时与源 ONNX 做输出漂移对比。
- v0.3：rtsp 验收——`rkdoctor rtsp` 用纯标准库客户端打开摄像头流，
  测实测帧率/丢包/抖动/首帧时间/时间戳健康，装有 OpenCV 时抽查解码
  （黑帧/冻结），给出 `HEALTHY / DEGRADED / BROKEN` 判定；URL 密码一律脱敏。
- v0.4（当前）：convert 转换三件套——`convert check` 转前体检（纯标准库解析
  ONNX 结构：动态维度/控制流算子/敏感算子/量化尾巴，给出 READY/RISKY/
  LIKELY_TO_FAIL）、`convert recipe` 生成官方 Toolkit2 转换脚本（只生成不执行）、
  `convert verify` 转后验收（复用 model 诊断）。

许可证：[Apache-2.0 全文](LICENSE)。

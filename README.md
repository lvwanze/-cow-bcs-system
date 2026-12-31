# 基于 YOLO 的奶牛体况智能评定系统（cow-bcs-system）

实训个人项目：奶牛体况评分（BCS）目标检测 + 业务闭环（评定 → 人工复核 → 异常预警 → 配种日粮建议 → 个体档案 → 统计报告）。

## 技术底座

本仓库构建在 **ODPlatform**（通用视觉平台，目标检测优先）之上：

- 底座代码对应讲义包 **d9-web（0.8.0）**，由课程讲义（D1~D10）中的完整文件代码提取重建；
- 按毕设指南约定，**老师的演示应用（apps/desktop、apps/api、apps/web）不随本仓库分发**——奶牛系统的 Web 端界面与业务数据库全部自研，`src/odplatform/` 核心库（数据转换/质检/划分版本/训练归档/评估/导出/推理）作为底座原样使用并保留其测试。

## 数据集

[奶牛体况评分目标检测数据集（ScienceDB, DOI 10.57760/sciencedb.16704）](https://www.scidb.cn/detail?dataSetId=16b8bdaf31ee4c8b9891fc7e9df6e41c)：53,566 张牧场实拍图，Pascal VOC 标注，BCS 五档（3.25 / 3.5 / 3.75 / 4.0 / 4.25），采集自安徽、江苏、甘肃规模化牧场。许可 **CC BY 4.0**，使用时按官方要求引用 DOI。

## 快速开始

```bash
uv sync                      # 核心库环境（Python 3.12，uv 管理）
uv run odp init              # 初始化工作区
uv run pytest -q             # 底座测试（787 项）
```

真实训练按需装可选依赖组，注意几个 extra 写在同一条命令里：

```bash
uv sync --extra train --extra export --extra infer
```

## 目录结构

```
src/odplatform/     底座核心库（odp 命令行入口）
tests/              底座测试
docs/               底座设计文档（requirements/adr）+ 本项目开发计划
configs/            项目配置（工作区建立后生成：datasets/train/infer）
data/raw/cow_bcs/   原始数据集放置处（不进 git）
```

## 开发阶段

P0 底座与环境 ✅ → P1 数据导入与 YOLO11n 基线 → P2 算法扩展（质检项/多模型对比/分场景评估）→ P3 Web 系统与业务库表 → P4 实验填表 → P5 论文素材。详见 [docs/开发计划.md](docs/开发计划.md)。

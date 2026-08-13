# AIXSILICON Catalog Repo

已发布资产索引、兼容矩阵和成熟度（Unified Catalog）。

Catalog 回答的问题：**已发布了哪些可复用资产，版本、VLNV、成熟度和兼容性是什么。**

## 索引内容

Catalog 至少索引以下资产类型：

- IP / CBB / VIP / HWIF / DV Common
- Techlib / Model / Tool / Workflow / Reference SoC

每项包含：VLNV 或 Package ID、Git URL、Release Tag、Commit SHA、SemVer、依赖、
兼容矩阵、成熟度、许可证、Owner、质量摘要和 Evidence 引用。

## 与 Manifest 的边界

- Manifest 管仓库布局（哪些仓库、放哪里）；
- Catalog 管发布资产（什么版本、兼容什么）；
- 本地开发 Manifest 不能取代发布 Catalog。

## 目录结构（规划）

```text
catalog/
├── assets/          # 按类型索引
├── compatibility/   # 兼容矩阵
├── maturity/        # 成熟度
└── evidence/        # 质量摘要与 Evidence 引用
```

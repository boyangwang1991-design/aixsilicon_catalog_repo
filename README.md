# AIXSILICON Catalog Repo (`aixsilicon_catalog_repo`)

AIXSILICON 生态的**统一资产目录（Unified Catalog）与去中心化 VLNV 地址簿/解析工具**。

本仓同时承载两项核心职责：
1. **已发布资产索引（`catalog/` & `schemas/`）**：记录已发布可复用资产（IP / CBB / VIP / HWIF / DV Common 等）的 VLNV、版本、成熟度、兼容性与 Evidence 引用（Schema 见 [`schemas/catalog-asset.schema.json`](schemas/catalog-asset.schema.json)）。
2. **去中心化多仓 VLNV 地址簿与零依赖解析器（`repos.yaml` / `index.json` / `scripts/`）**：
   - [`repos.yaml`](repos.yaml)：映射 `aixsilicon:<lib>:*` VLNV 前缀到对应 GitHub URL 与文档入口；
   - [`scripts/build_index.py`](scripts/build_index.py) → [`index.json`](index.json)：扫描本地平级仓库中的 CAPI=2 `.core` 文件，避免手工双维护；
   - [`scripts/resolve_vlnv.py`](scripts/resolve_vlnv.py)：供开发者与 AI Skill 按 VLNV 优先定位本地平级仓（默认**只读**），缺失时回退到 GitHub URL，并可一键生成局部 `fusesoc.conf` 与轻锁 `deps.lock.yaml`。

> 所有脚本均使用 **Python 3.11+ 标准库**，无需安装任何第三方依赖。

---

## 目录结构

```text
aixsilicon_catalog_repo/
├── catalog/                 # 已发布资产索引、兼容矩阵与成熟度条目
│   ├── assets/              # 按资产条目维护的 YAML
│   └── index.yaml           # 发布资产总索引
├── schemas/                 # 资产条目 JSON Schema
├── repos.yaml               # 去中心化多仓 VLNV 地址簿
├── index.json               # 自动扫描生成的 .core VLNV 索引
├── fusesoc.conf.template    # 纯开源用户 FuseSoC 模板
└── scripts/                 # 零依赖标准库解析/索引脚本
```

---

## 快速使用

### 1. 按 VLNV 定位隔壁仓（供人或 AI Skill 使用）

```bash
# 解析单个 VLNV（优先查 ../ 平级目录或 AIX_REPOS_ROOT）
python scripts/resolve_vlnv.py aixsilicon:vip:axi4:1.0.0

# 省略版本号时匹配同名最新 core，并输出 JSON 给 Skill 使用
python scripts/resolve_vlnv.py aixsilicon:vip:axi4 --json

# 本地缺少该仓时，按需浅克隆到平级目录
python scripts/resolve_vlnv.py aixsilicon:hwif:axi4 --fetch
```

### 2. 从当前项目的 `.core` 自动生成局部 `fusesoc.conf` 与上游 SHA 锁

```bash
python scripts/resolve_vlnv.py \
  --from-core ../my_ip_repo/my_ip.core \
  --emit-fusesoc-conf ../my_ip_repo/fusesoc.local.conf \
  --emit-lock ../my_ip_repo/deps.lock.yaml
```

- 本地已存在的平级仓会以 `sync-type = local` 写入 `fusesoc.local.conf`（零下载、实时联调）；
- 本地不存在的仓会以 `sync-type = git` 写入（交给 FuseSoC 自动从 GitHub 拉取）；
- `deps.lock.yaml` 记录上游仓精确 `commit SHA` 与 `dirty` 状态，便于验证证据复现。

### 3. 刷新本地 VLNV 索引

```bash
python scripts/build_index.py --repos-root .. --output index.json
```

### 4. 纯开源用户直接使用 FuseSoC（无需任何 Skill）

参考 [`fusesoc.conf.template`](fusesoc.conf.template)，将所需库段落复制到你的项目 `fusesoc.conf` 后运行 `fusesoc library update` 即可。

---

## 跨仓协作约定（AI Skill 必守）

1. **外部 VLNV 仓默认只读**：通过 `resolve_vlnv.py` 定位到的隔壁仓（如 `../aixsilicon_vip_repo`）仅作参考与仿真依赖，禁止在开发当前 IP 时顺手修改上游仓。
2. **局部配置不入库**：生成的 `fusesoc.local.conf` 包含本机路径，应加入 `.gitignore`。
3. **验证收尾记 SHA**：在 IP/CBB 验证通过或发布时，通过 `--emit-lock` 固化所引用的上游 VLNV 仓库 commit SHA。
4. **公共索引不泄露私有仓**：刷新公共 `index.json` 时默认跳过 `visibility: private` 仓库。


## 阡陌重建期间的发现边界（2026-12-06）

qianmo-bus当前main已提交并上传重新研发文档（05fe287），没有可解析的.core。当前index.json已撤下其13条旧core记录，qianmo-bus仓库记录保留且cores_count为0；本次定向刷新没有改动其他仓库的索引条目。

旧索引保存在[历史快照](catalog/history/qianmo-bus-before-rebuild.json)，各条保留原索引commit；它与后来冻结的legacy-before-rebuild-20261205参考tag分别标识，不混同版本。历史快照不加入catalog/index.yaml或默认core发现，不能用于宣称当前工作树可构建。旧tag已于2026-12-06推送至GitHub，可通过[归档基线](https://github.com/boyangwang1991-design/qianmo-bus/tree/legacy-before-rebuild-20261205)访问。

阡陌新规划的target_vlnv不是已发布资产，不为补齐索引制造空core。后续实际core及交付证据形成后再按正常扫描流程加入当前发现入口。

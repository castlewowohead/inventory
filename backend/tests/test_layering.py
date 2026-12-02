"""分层约定的可执行守卫（2026-12-02 分包时加入）。

`docs/struct.md` 的「分层约定与文档检查」那一节写着一串规则：API 不直接操作数据库、
查询只写在 Repository 里、`documents/` 一行代码都不访问网络、service 子包只许单向
依赖。那些规则**全都只写在文档里**，于是它们被破掉的时候没有任何东西会响。

分包那一次就证明了这件事：三个 service 模块里积了 12 处 `select(`、7 处 `update(`、
2 处旧式 `session.query(`，`docs/struct.md` 的目录树漏了 6 个已经存在的模块，而测试
全绿。破掉这些约定**不会让任何用例失败**——只会少预加载一个关系然后多打几十条
SQL，或者漏掉一个 `handed_off_at` 条件然后改掉一行已经进了审核的内容。

所以这些规则在这里变成断言。本文件不测业务规则，只测「结构本身是否还是文档说的
那样」。

⚠️ 新增一个 service 子包时要把它加进 `SERVICE_LAYERS`——漏加不会报错，只会让它的
依赖方向**静悄悄地不再被守**。`test_service_layers_cover_disk` 就是为了拦住这个遗漏。
`api/schemas/` 的模块名也从 `SERVICE_LAYERS` 取，所以那一行是两层共用的事实来源。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"

# 业务层子包的依赖顺序：靠后的可以 import 靠前的，反过来不行。
#
# 这个顺序**不是规划出来的，是量出来的**：分包之前这些模块之间的依赖本来就构成这条
# 链。所以它不是一个美学主张而是一条事实；哪天它真的需要改，说明业务关系变了，
# 那时候要改的是 `docs/struct.md` 里的论证，不是在这里偷偷挪一个名字。
SERVICE_LAYERS = (
    "shared",
    "catalog",
    "purchasing",
    "invoicing",
    "spreadsheets",
    "intake",
)
SERVICE_RANK = {name: index for index, name in enumerate(SERVICE_LAYERS)}

# 仓储子包与 service 子包一一对应。`shared` 与 `spreadsheets` 没有仓储，**刻意没有
# 对应目录**——建一个空的只会让人以为漏写了。
REPOSITORY_PACKAGES = ("catalog", "purchasing", "invoicing", "intake")

# 构造查询的入口。Service 里出现任何一个，就意味着预加载策略、排序口径或乐观锁条件
# 被写进了两层，改一处漏一处不会报错。
QUERY_BUILDERS = frozenset({"select", "update", "delete", "insert"})

# 直接拿 Session 查询的写法。⚠️ `session.query(` 是 SQLAlchemy 1.x 的旧式 API：
# 守卫最初只查 `select(`，于是放过了 `services/intake/batches.py` 里两处
# `session.query(...)`。少查一种写法，守卫就会给出「已经干净了」的假结论。
SESSION_QUERY_CALLS = ("query", "scalars", "scalar", "execute")

# 事务边界本来就属于 Service，作用对象是仓储交回来的实体，不在禁止之列。
SESSION_TRANSACTION_CALLS = (
    "add", "add_all", "delete", "flush", "refresh", "expire", "expire_all", "get",
)

# `documents/` 只用 Pillow 与 pypdf 做本地计算。把本地图像处理混进会发网络请求的模块，
# 「哪些代码会往外打请求」就再也说不清了——而那是换 OCR 厂商和排查费用时唯一的抓手。
NETWORK_MODULES = frozenset({
    "requests", "httpx", "urllib", "urllib3", "http", "socket", "aiohttp",
    "boto3", "botocore", "dashscope", "openai", "anthropic",
})


def _python_files(*relative: str) -> list[Path]:
    found: list[Path] = []
    for part in relative:
        for path in sorted((SRC_DIR / part).rglob("*.py")):
            if "__pycache__" not in path.parts:
                found.append(path)
    return found


def _subpackages(parent: str) -> set[str]:
    return {
        path.name
        for path in (SRC_DIR / parent).iterdir()
        if path.is_dir() and path.name != "__pycache__"
    }


def _shown(path: Path) -> str:
    return path.relative_to(BACKEND_DIR).as_posix()


def _imports(path: Path) -> list[tuple[int, str, tuple[str, ...]]]:
    """(行号, 模块路径, 导入的名字)。`import x.y` 与 `from x import y` 都归一到这里。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: list[tuple[int, str, tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            out.append((node.lineno, node.module, tuple(a.name for a in node.names)))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                out.append((node.lineno, alias.name, ()))
    return out


def _session_query_sites(path: Path) -> list[str]:
    """文件里直接拿 Session 查询的调用点。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in SESSION_QUERY_CALLS:
            continue
        target = node.func.value
        name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", "")
        if "session" in str(name).lower():
            hits.append(f"{_shown(path)}:{node.lineno}: {name}.{node.func.attr}(...)")
    return hits


# --- service 子包的依赖方向 ---------------------------------------------------


def test_service_layers_cover_disk() -> None:
    on_disk = _subpackages("services")
    assert on_disk == set(SERVICE_LAYERS), (
        f"services 子包与 SERVICE_LAYERS 不一致：磁盘上是 {sorted(on_disk)}，"
        f"本文件列的是 {sorted(SERVICE_LAYERS)}。"
        "新增子包时要同时想清楚它在依赖链上的位置，否则它的依赖方向不会被守。"
    )


def test_repository_packages_mirror_services() -> None:
    on_disk = _subpackages("repositories")
    assert on_disk == set(REPOSITORY_PACKAGES)
    assert set(REPOSITORY_PACKAGES) <= set(SERVICE_LAYERS), (
        "仓储子包的名字必须取自 service 子包：两层用不同的分法，"
        "「这个 feature 的仓储在哪」就要换一套规则去找。"
    )


def test_service_packages_depend_in_one_direction() -> None:
    violations: list[str] = []
    for path in _python_files("services"):
        package = path.parent.name
        if package not in SERVICE_RANK:
            continue
        for lineno, module, _ in _imports(path):
            match = re.match(r"src\.services\.([a-z_]+)", module)
            if not match:
                continue
            other = match.group(1)
            if other == package or other not in SERVICE_RANK:
                continue
            if SERVICE_RANK[other] > SERVICE_RANK[package]:
                violations.append(
                    f"{_shown(path)}:{lineno} -> services/{other}"
                    f"（{package} 在 {other} 之前，不能反向依赖）"
                )
    assert not violations, (
        "service 子包出现逆向依赖：\n  " + "\n  ".join(violations)
        + f"\n允许的方向：{' -> '.join(SERVICE_LAYERS)}"
    )


def test_services_do_not_import_the_presentation_layer() -> None:
    offenders = [
        f"{_shown(path)}:{lineno} -> {module}"
        for path in _python_files("services")
        for lineno, module, _ in _imports(path)
        if module.startswith("src.api")
    ]
    assert not offenders, "Service 不许 import 表示层：\n  " + "\n  ".join(offenders)


# --- api/schemas/ 的模块名与依赖方向 ------------------------------------------
#
# `api/schemas/` 的模块名取自上面那条链，外加一个 `request`：请求体、必填字段、查询
# 参数，不属于任何 feature（`health.py` 之外的 6 个 api 模块全都在用）。把它当成排在
# 最前面的一层，于是「右边可以 import 左边」对它也成立：feature 模块可以用请求
# helper，`request.py` 不许反过来认识任何一个 feature。

SCHEMA_REQUEST_MODULE = "request"
SCHEMA_RANK = {SCHEMA_REQUEST_MODULE: -1, **SERVICE_RANK}
SCHEMAS_DIR = SRC_DIR / "api" / "schemas"


def _schema_modules() -> set[str]:
    return {
        path.stem
        for path in SCHEMAS_DIR.glob("*.py")
        if path.stem != "__init__"
    }


def test_schema_modules_are_named_after_service_layers() -> None:
    """序列化模块按 feature 命名，名字从 `SERVICE_LAYERS` 里取。

    ⚠️ 拆分前这里是一个 1364 行的 `schemas.py`，import 了 10 个 service 模块的类型。
    真正的风险不是它长，而是**按技术角色再切一次**：切出一个 `helpers.py` 或一个
    `prices.py`，「这个 feature 的序列化在哪」就要换一套规则去找——而 `schemas/`
    是 API 层唯一有机会长出第二套分法的地方。
    """
    unknown = sorted(_schema_modules() - set(SCHEMA_RANK))
    assert not unknown, (
        f"api/schemas/ 出现了不在依赖链上的模块名：{unknown}。"
        f"允许的名字是 {list(SERVICE_LAYERS)} 加一个 {SCHEMA_REQUEST_MODULE!r}。"
        "新的序列化属于哪个 feature 就放进那个模块；如果它看起来谁都不属于，"
        "先问是不是把两件事混在一个函数里了。"
    )


def test_schema_modules_depend_in_one_direction() -> None:
    violations: list[str] = []
    for path in sorted(SCHEMAS_DIR.glob("*.py")):
        module_name = path.stem
        if module_name not in SCHEMA_RANK:
            continue  # 名字本身的问题由上一条断言报
        for lineno, module, _ in _imports(path):
            match = re.match(r"src\.api\.schemas\.([a-z_]+)", module)
            if not match:
                continue
            other = match.group(1)
            if other == module_name or other not in SCHEMA_RANK:
                continue
            if SCHEMA_RANK[other] > SCHEMA_RANK[module_name]:
                violations.append(
                    f"{_shown(path)}:{lineno} -> schemas/{other}"
                    f"（{module_name} 在 {other} 之前，不能反向依赖）"
                )
    assert not violations, (
        "api/schemas/ 出现逆向依赖：\n  " + "\n  ".join(violations)
        + f"\n允许的方向：{SCHEMA_REQUEST_MODULE} -> " + " -> ".join(SERVICE_LAYERS)
    )


def test_schemas_package_does_not_re_export() -> None:
    """`schemas/__init__.py` 里不许有 import。

    一旦它把各模块的名字再搬一遍，`from src.api.schemas import invoice_payload` 就又能
    写了，于是「哪个接口用了哪个 feature 的序列化」再也看不出来——而那是分模块唯一
    想换来的东西。方便是真的方便，所以这条规则需要有人守。
    """
    offenders = [
        f"api/schemas/__init__.py:{lineno}: import {module}"
        for lineno, module, _ in _imports(SCHEMAS_DIR / "__init__.py")
    ]
    assert not offenders, (
        "schemas/__init__.py 做了 re-export：\n  " + "\n  ".join(offenders)
        + "\n调用方写全路径（from src.api.schemas.invoicing import invoice_payload），"
        "import 行变长就是「这条边存在」的提醒。"
    )


# --- 查询只写在 Repository 里 -------------------------------------------------


def test_services_do_not_build_queries() -> None:
    offenders: list[str] = []
    for path in _python_files("services"):
        for lineno, module, names in _imports(path):
            if module == "sqlalchemy" and QUERY_BUILDERS & set(names):
                shown = ", ".join(sorted(QUERY_BUILDERS & set(names)))
                offenders.append(
                    f"{_shown(path)}:{lineno}: from sqlalchemy import {shown}"
                )
        offenders.extend(_session_query_sites(path))
    assert not offenders, (
        "查询只写在 Repository 里（docs/struct.md 分层约定）。以下在 Service 层构造查询：\n  "
        + "\n  ".join(offenders)
        + "\n\nService 保留的是事务边界本身（"
        + "、".join(f"session.{name}()" for name in SESSION_TRANSACTION_CALLS[:4])
        + " 等），作用在仓储交回来的对象上。"
    )


def test_services_do_not_import_repository_privates() -> None:
    """仓储的私有符号不许跨层 import。

    Service 拿到一个 `_item_options` 这样的东西，就等于知道了「这张表要 joinedload
    哪几个关系」——预加载策略一改两层都得改，而漏掉一层不会报错。
    """
    offenders = [
        f"{_shown(path)}:{lineno}: from {module} import {name}"
        for path in _python_files("services")
        for lineno, module, names in _imports(path)
        if module.startswith("src.repositories")
        for name in names
        if name.startswith("_")
    ]
    assert not offenders, (
        "Service import 了仓储的私有符号：\n  " + "\n  ".join(offenders)
        + "\n需要共用就在仓储层公开它，并写明为什么。"
    )


# --- API 不直接操作数据库 -----------------------------------------------------


def test_api_does_not_touch_the_database() -> None:
    offenders: list[str] = []
    for path in _python_files("api"):
        for lineno, module, _ in _imports(path):
            if module.startswith("src.repositories"):
                offenders.append(f"{_shown(path)}:{lineno}: import {module}")
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "unit_of_work" in line:
                offenders.append(f"{_shown(path)}:{lineno}: unit_of_work")
        offenders.extend(_session_query_sites(path))
    assert not offenders, (
        "API 调用 Service，不直接操作数据库（docs/struct.md）：\n  "
        + "\n  ".join(offenders)
        + "\n⚠️ 把 Database 句柄传进 Service 的构造函数是依赖组装，不算违规；"
        "自己开事务或自己查询才算。"
    )


# --- documents/ 一行代码都不访问网络 ------------------------------------------


def test_documents_never_reach_the_network() -> None:
    offenders = [
        f"{_shown(path)}:{lineno}: import {module}"
        for path in _python_files("documents")
        for lineno, module, _ in _imports(path)
        if module.split(".")[0] in NETWORK_MODULES
    ]
    assert not offenders, (
        "documents/ 只做本地计算（Pillow 与 pypdf），不许访问网络：\n  "
        + "\n  ".join(offenders)
        + "\n外部服务属于 integrations/；混在一起，"
        "「哪些代码会往外打请求」就再也说不清了。"
    )


# --- 文档与磁盘一致 -----------------------------------------------------------


def test_struct_md_tree_matches_disk() -> None:
    """`docs/struct.md` 的目录树必须与磁盘上的模块一一对应。

    分包之前那棵树漏了 6 个已经存在的模块，而没有任何东西会提醒。一棵会悄悄过期的树
    比没有树更坏：读的人会以为自己已经知道有哪些模块了。
    """
    doc = (BACKEND_DIR / "docs" / "struct.md").read_text(encoding="utf-8")
    start = doc.index("```text")
    tree = doc[start:doc.index("```", start + 7)]
    listed = set(re.findall(r"([a-z_][a-z_0-9]*\.py)", tree))

    actual = {
        path.name
        for path in _python_files(
            "api", "services", "repositories", "documents", "integrations"
        )
        if path.name != "__init__.py"
    }
    actual |= {path.name for path in SRC_DIR.glob("*.py") if path.name != "__init__.py"}
    actual.add("app.py")  # backend/app.py，不在 src/ 下

    missing = sorted(actual - listed)
    extra = sorted(listed - actual)
    assert not missing, f"docs/struct.md 的目录树漏了这些已存在的模块：{missing}"
    assert not extra, f"docs/struct.md 的目录树写了这些不存在的模块：{extra}"

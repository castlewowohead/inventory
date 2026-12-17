"""与 feature 无关的请求形状处理：请求体、必填字段、查询参数。

health.py 之外的 6 个 api 模块全都在用，所以它不属于任何一个 feature，也不在依赖链上；
它**不 import 任何其他 schemas 模块**，其他模块也不 import 它的东西来做响应。

本模块只回答「形状对不对」：请求体是不是 JSON 对象、有没有不认识的字段、必填字段
在不在、查询参数能不能解析成整数。取值合法不合法（名称去空白后是否为空、单位白名单、
`kind` 的取值范围）一律留给 Service——两层都判一遍，改口径时漏掉一层就会出现
「接口说不行、Service 说可以」。

未知字段**直接拒绝**而不是忽略：前端把 `name_zh` 写成 `nameZh` 时，忽略意味着用户填的
中文名被静默丢弃，录入的人要到很久以后才发现。

⚠️ `query_bool` 与 `query_kind` 原先住在「采购记录（步骤 04）」那一段里，而
`query_bool` 被 4 个 api 模块用。按横幅分段的年代里它们看起来像采购记录的东西，
拆成模块时归到这里：请求 helper 没有 feature。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from flask import Request

from src.errors import ValidationError
from src.services.catalog.ingredients import UNSET
from src.services.purchasing.purchases import LINE_KIND_PURCHASE


def json_object(request: Request) -> dict[str, Any]:
    """取出请求体并确认它是一个 JSON 对象。

    `silent=True`：解析失败时不让 Flask 直接抛 400 HTML 异常，而是走本项目统一的
    错误结构，消息里说清期望的是什么。
    """
    payload = request.get_json(silent=True)
    if payload is None:
        raise ValidationError(
            "请求体必须是 JSON，且 Content-Type 为 application/json。"
        )
    if not isinstance(payload, dict):
        raise ValidationError("请求体必须是 JSON 对象（形如 {\"name\": \"...\"}）。")
    return payload


def optional_body_flag(request: Request, key: str) -> bool:
    """读一个**请求体可以整个不给**的布尔开关，没给就是 False。

    与 `json_object` 的差别是请求体本身可不可选：那一个用在「请求体就是参数」的
    接口上，这一个用在「POST 本身就是动作，偶尔多带一句确认」的接口上
    （`/food-item-intake/book` 的 `accept_amount_mismatch` 是第一个）。

    ⚠️ **只认真正的布尔，不认 `"true"` 这种字符串。** 这类开关的含义都是
    「人点过那一下」，而一个写错类型的字符串被当成真，会让那个前提悄悄失效——
    与未知字段直接拒绝同一条理由。
    """
    payload = request.get_json(silent=True)
    if payload is None:
        return False
    if not isinstance(payload, dict):
        raise ValidationError("请求体必须是 JSON 对象。")
    reject_unknown_fields(payload, (key,))
    value = payload.get(key, False)
    if not isinstance(value, bool):
        raise ValidationError(
            f"{key} 必须是 true 或 false。", details={"field": key}
        )
    return value


def book_body(request: Request) -> tuple[bool, dict[int, dict[str, Any]]]:
    """Parse one batch booking request with per-line package decisions."""
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        raise ValidationError("请求体必须是 JSON 对象。")
    reject_unknown_fields(payload, ("accept_amount_mismatch", "pack_specs"))
    accept = payload.get("accept_amount_mismatch", False)
    if type(accept) is not bool:
        raise ValidationError("accept_amount_mismatch 必须是布尔值。")
    raw = payload.get("pack_specs", {})
    if not isinstance(raw, dict):
        raise ValidationError("pack_specs 必须是按行号索引的对象。")
    decisions: dict[int, dict[str, Any]] = {}
    for key, decision in raw.items():
        if not isinstance(key, str) or not key.isdecimal() or not isinstance(decision, dict):
            raise ValidationError("包装规格的行号或选择格式无效。", details={"field": "pack_specs"})
        reject_unknown_fields(decision, (
            "mode", "purchase_unit", "pack_size", "pack_unit", "levels", "spec_text",
            "remember", "change_kind", "reason",
        ))
        decisions[int(key)] = decision
    return accept, decisions


def reject_unknown_fields(payload: Mapping[str, Any], allowed: Iterable[str]) -> None:
    """拒绝不认识的字段，避免写错字段名时静默丢数据。"""
    allowed_set = set(allowed)
    unknown = sorted(set(payload) - allowed_set)
    if unknown:
        raise ValidationError(
            f"不认识的字段：{', '.join(unknown)}。"
            f"可用字段：{', '.join(sorted(allowed_set))}。",
            details={"unknown_fields": unknown},
        )


def require_present(payload: Mapping[str, Any], required: Iterable[str]) -> None:
    """必填字段必须出现在请求体里（值本身的合法性由 Service 判断）。"""
    missing = sorted(key for key in required if key not in payload)
    if missing:
        raise ValidationError(
            f"缺少必填字段：{', '.join(missing)}。",
            details={"missing_fields": missing},
        )


def require_non_empty(payload: Mapping[str, Any]) -> None:
    """局部更新至少要带一个字段，空请求体按明确的错误拒绝而不是假装改过了。"""
    if not payload:
        raise ValidationError("请求体里没有要修改的字段。")


def field(payload: Mapping[str, Any], key: str) -> Any:
    """取可选字段：没出现就返回 UNSET（保持原值），出现 null 则原样传给 Service。"""
    return payload.get(key, UNSET)


def query_int(
    args: Mapping[str, str], key: str, default: int | None = None
) -> int | None:
    """解析整数查询参数。空值按未提供处理；写了但不是整数则报错。"""
    raw = args.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValidationError(
            f"查询参数 {key} 必须是整数，收到 {raw!r}。", details={"field": key}
        ) from exc


def query_text(args: Mapping[str, str], key: str) -> str | None:
    """取文本查询参数。空白等于未提供。"""
    raw = args.get(key)
    if raw is None or not raw.strip():
        return None
    return raw


def query_bool(args: Mapping[str, str], key: str) -> bool | None:
    """解析三态布尔查询参数：未提供返回 None，于是「不筛选」和「筛 false」分得开。

    只认 true/false/1/0/yes/no，其余明确报错。宽松解释（例如把 `undated=maybe`
    当成 false）会让人以为筛过了，实际看到的是全量数据。
    """
    raw = args.get(key)
    if raw is None or not raw.strip():
        return None
    text = raw.strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise ValidationError(
        f"查询参数 {key} 必须是 true 或 false，收到 {raw!r}。", details={"field": key}
    )


def query_kind(args: Mapping[str, str]) -> str:
    """解析 `kind` 查询参数。缺省只要正常采购行。

    取值校验留给 Service（`SEARCH_KINDS` 白名单在那边），本层只负责「没传就用默认」。
    """
    raw = args.get("kind")
    if raw is None or not raw.strip():
        return LINE_KIND_PURCHASE
    return raw.strip()

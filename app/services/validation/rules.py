"""规则校验 / 跨字段一致性（防错）。纯函数，无 IO。"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

DATE_RE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?")
CURRENCY_ALIASES = {
    "人民币": "CNY",
    "rmb": "CNY",
    "cny": "CNY",
    "¥": "CNY",
    "￥": "CNY",
    "元": "CNY",
    "美元": "USD",
    "usd": "USD",
    "美金": "USD",
    "欧元": "EUR",
    "eur": "EUR",
    "港币": "HKD",
    "港元": "HKD",
    "hkd": "HKD",
    "日元": "JPY",
    "jpy": "JPY",
}
CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "壹": 1,
    "贰": 2,
    "叁": 3,
    "肆": 4,
    "伍": 5,
    "陆": 6,
    "柒": 7,
    "捌": 8,
    "玖": 9,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
CN_UNITS = {"拾": 10, "十": 10, "佰": 100, "百": 100, "仟": 1000, "千": 1000}


def parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    match = DATE_RE.search(text)
    if not match:
        return None
    year, month, day = (int(x) for x in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_money(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace(",", "").replace("，", "")
    text = re.sub(r"^(人民币|rmb|cny|￥|¥)", "", text, flags=re.IGNORECASE).strip()
    multiplier = 1.0
    if "亿" in text:
        multiplier = 100_000_000.0
        text = text.replace("亿", "")
    elif "万" in text:
        multiplier = 10_000.0
        text = text.replace("万", "")
    text = re.sub(r"[元圆整正]", "", text)
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    return float(match.group()) * multiplier


def _cn_to_number(text: str) -> int | None:
    total = 0
    section = 0
    number = 0
    seen = False
    for ch in text:
        if ch in CN_DIGITS:
            number = CN_DIGITS[ch]
            seen = True
        elif ch in CN_UNITS:
            if number == 0:
                number = 1
            section += number * CN_UNITS[ch]
            number = 0
            seen = True
        elif ch == "万":
            section = (section + number) * 10_000
            total += section
            section = 0
            number = 0
            seen = True
        elif ch == "亿":
            total = (total + section + number) * 100_000_000
            section = 0
            number = 0
            seen = True
        # 其它字符（人民币/整/元等）忽略
    if not seen:
        return None
    return total + section + number


def parse_chinese_amount(text: Any) -> float | None:
    """解析中文大写金额（用于金额大小写一致性校验）。无法可靠解析时返回 None。"""
    if not text:
        return None
    raw = str(text).strip()
    raw = re.sub(r"^(人民币|rmb|cny|￥|¥)\s*", "", raw, flags=re.IGNORECASE).strip()
    raw = raw.replace("整", "").replace("正", "").replace(" ", "")
    # 数字混写（如 "100000.00元"）直接走 parse_money
    if re.search(r"\d", raw):
        return parse_money(raw)
    integer_part = raw
    for sep in ("元", "圆"):
        if sep in integer_part:
            integer_part = integer_part.split(sep)[0]
            break
    value = _cn_to_number(integer_part)
    return float(value) if value is not None else None


def normalize_currency(value: Any) -> str:
    text = str(value or "").strip().lower()
    return CURRENCY_ALIASES.get(text, text.upper())


def _fields(schema: dict) -> dict[str, dict]:
    return {
        f["name"]: f
        for f in (schema or {}).get("fields", [])
        if isinstance(f, dict) and f.get("name")
    }


def _values(extracted: dict) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name, entry in (extracted or {}).items():
        if isinstance(entry, dict):
            value = entry.get("value")
            if value is not None and not (isinstance(value, str) and not value.strip()):
                values[name] = value
    return values


def _error(rule: str, field: str | None, message: str, **extra: Any) -> dict:
    payload = {"type": "rule", "rule": rule, "field": field, "message": message}
    payload.update(extra)
    return payload


def check_rules(schema: dict, extracted: dict) -> list[dict]:
    """类型 / 范围 / 日期先后 / 币种 / 金额大小写 / 甲乙方一致性。"""
    errors: list[dict] = []
    fields = _fields(schema)
    values = _values(extracted)
    rules = (schema or {}).get("rules") or {}

    # ---- 1. 单字段类型 / 格式 ----
    for name, spec in fields.items():
        value = values.get(name)
        if value is None:
            continue
        field_type = spec.get("type", "string")
        if field_type == "date":
            if parse_date(value) is None:
                errors.append(_error("date_format", name, f"{spec.get('label', name)} 不是合法日期: {value!r}"))
        elif field_type in {"money", "number"}:
            if parse_money(value) is None:
                errors.append(_error("number_format", name, f"{spec.get('label', name)} 不是合法数值: {value!r}"))
        elif field_type == "enum":
            allowed = {normalize_currency(v) for v in spec.get("enum") or []}
            if allowed and normalize_currency(value) not in allowed:
                errors.append(
                    _error("enum", name, f"{spec.get('label', name)} 取值 {value!r} 不在允许范围 {sorted(allowed)}")
                )
        pattern = spec.get("pattern")
        if pattern and field_type == "string":
            if not re.fullmatch(pattern, str(value).strip()):
                errors.append(_error("pattern", name, f"{spec.get('label', name)} 不满足格式 {pattern}"))

    # ---- 2. 日期先后 ----
    date_orders = list(rules.get("date_order") or [])
    if not date_orders:
        date_orders = [["signing_date", "effective_date", "expiry_date"]]
    for chain in date_orders:
        parsed: list[tuple[str, date]] = []
        for field_name in chain:
            if field_name in values:
                parsed_date = parse_date(values[field_name])
                if parsed_date is not None:
                    parsed.append((field_name, parsed_date))
        for (prev_name, prev_date), (next_name, next_date) in zip(parsed, parsed[1:]):
            if prev_date > next_date:
                errors.append(
                    _error(
                        "date_order",
                        next_name,
                        f"{next_name}({next_date}) 不能早于 {prev_name}({prev_date})",
                    )
                )
        for field_name, parsed_date in parsed:
            if parsed_date.year < 1990 or parsed_date.year > 2100:
                errors.append(_error("date_range", field_name, f"{field_name} 年份异常: {parsed_date.year}"))

    # ---- 3. 金额 > 0 ----
    positive_fields = rules.get("positive_amount") or ["total_amount"]
    for field_name in positive_fields:
        amount = parse_money(values.get(field_name))
        if amount is not None and amount <= 0:
            errors.append(_error("amount_positive", field_name, f"{field_name} 金额必须大于 0，当前为 {amount}"))

    # ---- 4. 币种 ----
    currency_field = rules.get("currency_field") or "currency"
    if currency_field in values:
        currency = normalize_currency(values[currency_field])
        if currency not in {"CNY", "USD", "EUR", "HKD", "JPY"}:
            errors.append(_error("currency", currency_field, f"不支持的币种: {values[currency_field]!r}"))

    # ---- 5. 金额大小写一致性 ----
    words_field = rules.get("amount_words_field")
    amount_field = (rules.get("positive_amount") or ["total_amount"])[0]
    if words_field and words_field in values and amount_field in values:
        amount = parse_money(values[amount_field])
        words_amount = parse_chinese_amount(values[words_field])
        if amount is not None and words_amount is not None:
            tolerance = max(1.0, amount * 0.001)
            if abs(amount - words_amount) > tolerance:
                errors.append(
                    _error(
                        "amount_words_mismatch",
                        words_field,
                        f"金额大小写不一致：数字 {amount:g} vs 大写 {words_amount:g}",
                    )
                )

    # ---- 6. 甲乙方一致性 ----
    party_fields = rules.get("party_fields") or ["party_a", "party_b"]
    parties = [str(values[f]).strip() for f in party_fields if f in values]
    if len(parties) >= 2:
        normalized = [re.sub(r"\s+", "", p) for p in parties]
        if normalized[0] and normalized[0] == normalized[1]:
            errors.append(
                _error("party_conflict", party_fields[1], f"甲乙双方名称相同，疑似提取错误: {parties[1]!r}")
            )
        for p in parties:
            if len(p) < 2:
                errors.append(_error("party_invalid", party_fields[0], f"当事方名称过短: {p!r}"))

    return errors

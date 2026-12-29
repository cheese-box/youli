"""本地留存的网页观察，独立于用户陈述。"""

import hashlib
import re
from datetime import UTC, datetime
from uuid import uuid4

PAGES = {"客服会话", "商品详情", "订单详情", "售后进度"}


def order_fields(view):
    if view.get("page_type") not in PAGES:
        return {}
    text = view["text"].split("售后客服")[0].split("客服：")[0]
    patterns = {
        "order_number": r"^订单(?:号|编号)?[：: ]+([A-Za-z0-9_-]{4,60})",
        "seller": r"^(?:商家|店铺)[：: ]+([^\n]{1,80})$",
        "product": r"^([^\n¥￥]{1,80}?)\s*[¥￥]\d",
        "amount": r"^.*?[¥￥](\d+(?:\.\d{1,2})?)\s*$",
        "proof": r"^证据[：:]([^\n]{1,160})$",
        "purchase_date": r"^(?:下单时间|购买日期)[：: ]+(\d{4}-\d{2}-\d{2})",
    }
    fields = {}
    for key, pattern in patterns.items():
        values = set(v.strip() for v in re.findall(pattern, text, re.M) if v.strip())
        if len(values) == 1:
            fields[key] = values.pop()
    return fields


def archive(directory, cid, view, image):
    folder = directory / "evidence" / cid
    folder.mkdir(parents=True, exist_ok=True)
    ident = uuid4().hex
    path = folder / (ident + ".png")
    with path.open("xb") as stream:
        stream.write(image)
    return dict(
        id=ident,
        sha256=hashlib.sha256(image).hexdigest(),
        page=view["page_type"],
        captured_at=datetime.now(UTC).isoformat(),
        url=view["url"],
        order=view.get("order", {}),
    )

import json
import logging
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from app.agent.case_archive import REVIEWED, published_cases
from app.agent.semantics import (
    ALIASES,
    DisputeType,
    ObjectType,
    VectorIndex,
    concepts,
    infer,
    normalize,
    tokens,
)
from app.agent.statutes import by_reference, load_articles, topic_articles


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)
    id: str
    title: str
    content: str
    applicability: str
    source_name: str
    source_url: str
    source_verified: StrictBool
    checked_at: date
    exclude_topics: list[str] = Field(default_factory=list)
    topics: list[list[str]] = Field(min_length=1)

    @field_validator("exclude_topics")
    @classmethod
    def check_exclusions(cls, value):
        if not set(value) <= ALIASES.keys():
            raise ValueError("排除主题无法识别")
        return value

    @field_validator("source_url")
    @classmethod
    def check_url(cls, value):
        url = urlsplit(value)
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise ValueError("缺少可核对的来源")
        return value

    @field_validator("topics")
    @classmethod
    def check_topics(cls, value):
        if any(not group or not set(group) <= ALIASES.keys() for group in value):
            raise ValueError("适用主题缺失或无法识别")
        return value


class Law(Source):
    kind: Literal["law"]
    full_text: StrictBool = False
    issuer: str
    article: str
    status: Literal["effective"]
    effective_from: date
    effective_until: date | None = None


class Case(Source):
    case_kind: Literal["法院判决", "调解", "监管查处"] = "法院判决"
    kind: Literal["case"]
    status: Literal["published"]
    synthetic: StrictBool
    published_at: date
    object_types: list[ObjectType] = Field(min_length=1)
    dispute_types: list[DisputeType] = Field(min_length=1)
    outcome: str
    tags: list[str]
    related_laws: list[str]


RECORD = TypeAdapter(Annotated[Law | Case, Field(discriminator="kind")])


def eligible(row, today):
    if not row.source_verified or row.checked_at > today:
        return False
    if isinstance(row, Law):
        return row.effective_from <= today and (
            row.effective_until is None or today < row.effective_until
        )
    return not row.synthetic and row.published_at <= row.checked_at


def matches(row, terms):
    return not terms.intersection(row["exclude_topics"]) and all(
        terms.intersection(group) for group in row["topics"]
    )


def case_tier(row, objects, disputes):
    same_object = bool(objects.intersection(row["object_types"]))
    same_dispute = bool(disputes.intersection(row["dispute_types"]))
    if same_object and same_dispute:
        return 0, "同类对象与纠纷"
    if same_dispute:
        return 1, "跨品类参考" if objects else "同类纠纷"
    if same_object and not disputes:
        return 1, "同类对象"
    return None


class Knowledge:
    """只使用核对过的本地快照。按日重建，避免常驻进程跨越施行或失效边界。"""

    def __init__(self, path=None, today=date.today):
        self.use_corpus = path is None
        self.path = Path(path or Path(__file__).resolve().parents[1] / "data" / "knowledge.json")
        self.today = today
        self._day = None
        self._load(today())

    def _load(self, day):
        records = json.loads(self.path.read_text(encoding="utf-8"))
        self.articles = {}
        self.corpus_warning = ""
        if self.use_corpus:
            try:
                records += list(published_cases())
            except (OSError, ValueError, KeyError, TypeError) as exc:
                logging.getLogger(__name__).warning("跳过扩展案例 %s", exc)
                self.corpus_warning = "扩展案例不可用。"
            try:
                self.articles = load_articles(day)
                records += list(topic_articles(self.articles))
            except (OSError, ValueError) as exc:
                self.articles = {}
                self.corpus_warning = "扩展法律原文不可用，请检查快照和核对记录。"
                logging.getLogger(__name__).warning("跳过扩展法律快照 %s", exc)
        self.excluded = []
        entries = {}
        for position, raw in enumerate(records):
            try:
                record = RECORD.validate_python(raw)
            except ValidationError:
                self.excluded.append(position)
                continue
            if record.id in entries:
                raise ValueError(f"知识记录编号重复 {record.id}")
            if not eligible(record, day):
                self.excluded.append(position)
                continue
            entries[record.id] = record.model_dump(mode="json", exclude_none=True)
        self.rows = list(entries.values())
        self.index = VectorIndex(self.rows)
        self._day = day

    def search(self, query, object_types=(), dispute_types=()):
        day = self.today()
        if day != self._day:
            self._load(day)
        text = normalize(query)
        exact = by_reference(text, self.articles)
        if exact is not None:
            return {
                "ok": True,
                "query": query,
                "as_of": day.isoformat(),
                "object_types": [],
                "dispute_types": [],
                "laws": exact,
                "cases": [],
                "summary": f"按条号查到 {len(exact)} 条法律原文" if exact else "未查到指定法条",
                "limitations": self.corpus_warning
                or ("仅返回可核对的完整条文，最多五条。请逐一核对所请求的条号、款项及适用条件。"),
            }
        terms = concepts(text)
        objects = set(object_types) or infer(text, terms, ObjectType)
        disputes = set(dispute_types) or infer(text, terms, DisputeType)
        query_vector = self.index.encode(terms, tokens(text))
        laws, cases = [], []
        for row in self.rows:
            if not matches(row, terms):
                continue
            score = self.index.similarity(query_vector, row["id"])
            result = {
                k: v
                for k, v in row.items()
                if k not in {"topics", "tags", "related_laws", "exclude_topics"}
            }
            if row["kind"] == "law":
                laws.append((-len(row["topics"]), -score, row["id"], result))
                continue
            if object_types and not objects.intersection(row["object_types"]):
                continue
            if dispute_types and not disputes.intersection(row["dispute_types"]):
                continue
            tier = case_tier(row, objects, disputes)
            if tier is None and row["id"] in REVIEWED and not objects and not disputes:
                tier = (2, "仅主题相关")
            if tier is None:
                continue
            result["match"] = tier[1]
            result["related_laws"] = row["related_laws"]
            cases.append((tier[0], -score, row["id"], result))
        laws = [item[-1] for item in sorted(laws)[:5]]
        cases = [item[-1] for item in sorted(cases)[:3]]
        active = {law["id"] for law in laws}
        for case in cases:
            case["related_laws"] = [k for k in case["related_laws"] if k in active]
        return {
            "ok": True,
            "query": query,
            "as_of": day.isoformat(),
            "object_types": sorted(objects),
            "dispute_types": sorted(disputes),
            "laws": laws,
            "cases": cases,
            "summary": f"检索到 {len(laws)} 条法律依据和 {len(cases)} 个公开案例",
            "limitations": self.corpus_warning
            + (
                "本地资料有限，按检索日校验登记的有效期，请核对交易时间和原文。"
                "调解不等于判决，行政罚款不代表消费者获赔。案例结果仅供比较，关联规则不代表原判依据。无匹配时请补充事实或另查官方来源。"
            ),
        }

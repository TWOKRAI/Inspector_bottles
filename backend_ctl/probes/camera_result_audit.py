"""Offline H12 reconciliation of finite source and mandatory consumer observations.

The source key is the configured source identity, a capture epoch supplied by the
recorder, and the camera plugin's lifetime seq_id. SDK frame numbers can repeat
or arrive out of order. They are diagnostic metadata, independent of the key.
For a single-process-epoch replay CSV the source column names the source and the
caller assigns one explicit epoch to that recording.

Consumer records must be real observations of completed handling at each
mandatory boundary. Exclude preview-only consumers. A marker or bypass is not a
completed result even if the line rejects the product. Product checks require an
independent list of admitted products, required views and decisions, plus the
input frame keys used for each decision. Never infer these from arrival order.
The audit retains keys for one finite recording and is not a production collector.
The supplied source observations are its input boundary; it cannot detect frames
or triggers lost before that boundary without independently recorded expectations.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass


_FRAME_TERMINAL = frozenset({"ok", "no_code", "bad_code", "pass", "reject", "accepted", "rejected"})
_PRODUCT_TERMINAL = frozenset({"pass", "reject", "accepted", "rejected"})
_EXAMPLE_LIMIT = 8


@dataclass(frozen=True)
class FrameKey:
    source: str
    epoch: str
    seq_id: int

    def __post_init__(self) -> None:
        if not (
            isinstance(self.source, str)
            and self.source.strip()
            and isinstance(self.epoch, str)
            and self.epoch.strip()
            and type(self.seq_id) is int
            and self.seq_id > 0
        ):
            raise ValueError("FrameKey requires source, epoch and positive integer seq_id")


@dataclass(frozen=True)
class FrameInput:
    key: FrameKey
    sdk_frame_num: int | None = None
    product_id: str | None = None
    view_id: str | None = None


@dataclass(frozen=True)
class FrameResult:
    key: FrameKey
    consumer: str
    status: str


@dataclass(frozen=True)
class ProductInput:
    product_id: str
    required_views: Collection[str]
    required_consumers: Collection[str]


@dataclass(frozen=True)
class ProductResult:
    product_id: str
    consumer: str
    status: str
    frames: tuple[FrameKey, ...]


@dataclass(frozen=True)
class AuditReport:
    input_count: int
    result_count: int
    product_count: int
    product_result_count: int
    issues: dict[str, int]
    examples: dict[str, tuple[str, ...]]

    @property
    def ok(self) -> bool:
        return not self.issues


class _Issues:
    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()
        self.examples: dict[str, list[str]] = defaultdict(list)

    def add(self, name: str, example: object) -> None:
        self.counts[name] += 1
        if len(self.examples[name]) < _EXAMPLE_LIMIT:
            self.examples[name].append(repr(example))


def _named_set(values: Collection[str]) -> frozenset[str]:
    if isinstance(values, str) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
        raise ValueError("required names must be a nonempty collection of nonempty strings")
    names = frozenset(values)
    if len(names) != len(values):
        raise ValueError("duplicate required names")
    return names


def _audit_frames(
    inputs: Iterable[FrameInput],
    results: Iterable[FrameResult],
    required: dict[str, frozenset[str]],
    issues: _Issues,
) -> tuple[dict[FrameKey, FrameInput], int, int]:
    by_key: dict[FrameKey, FrameInput] = {}
    source_counts: Counter[str] = Counter()
    input_count = 0
    for frame in inputs:
        input_count += 1
        key = frame.key
        source_counts[key.source] += 1
        if key.source not in required:
            issues.add("unexpected_source", key)
        if key in by_key:
            issues.add("duplicate_input", key)
        else:
            by_key[key] = frame
    if not input_count:
        issues.add("empty_inputs", "no source frames")
    for source in required:
        if not source_counts[source]:
            issues.add("missing_source", source)

    seen: set[tuple[FrameKey, str]] = set()
    result_count = 0
    for result in results:
        result_count += 1
        pair = (result.key, result.consumer)
        if pair in seen:
            issues.add("duplicate_result", pair)
        else:
            seen.add(pair)
        if result.key not in by_key:
            issues.add("foreign_result", pair)
        elif result.consumer not in required.get(result.key.source, ()):
            issues.add("unexpected_consumer", pair)
        if result.status not in _FRAME_TERMINAL:
            issues.add("invalid_result_status", (pair, result.status))
    for key in by_key:
        for consumer in required.get(key.source, ()):
            if (key, consumer) not in seen:
                issues.add("missing_result", (key, consumer))
    return by_key, input_count, result_count


def _audit_products(
    frames: Mapping[FrameKey, FrameInput],
    products: Iterable[ProductInput],
    results: Iterable[ProductResult],
    require_products: bool,
    issues: _Issues,
) -> tuple[int, int]:
    specs: dict[str, tuple[frozenset[str], frozenset[str]]] = {}
    product_count = 0
    for product in products:
        product_count += 1
        if not isinstance(product.product_id, str) or not product.product_id.strip():
            raise ValueError("product_id must identify an admitted product")
        spec = (_named_set(product.required_views), _named_set(product.required_consumers))
        if product.product_id in specs:
            issues.add("duplicate_product", product.product_id)
        else:
            specs[product.product_id] = spec

    # Product audit is requested explicitly, by admission, by assignment, or by
    # product result records. Materialize results only for this finite audit.
    results = list(results)
    has_assignments = any(f.product_id is not None or f.view_id is not None for f in frames.values())
    if not (require_products or specs or results or has_assignments):
        return 0, 0
    if not specs:
        issues.add("empty_products", "no admitted products")
    by_product: dict[str, dict[str, FrameKey]] = defaultdict(dict)
    for frame in frames.values():
        product_id = frame.product_id
        view_id = frame.view_id
        if not (isinstance(product_id, str) and product_id.strip() and isinstance(view_id, str) and view_id.strip()):
            issues.add("unassigned_product_frame", frame.key)
            continue
        if product_id not in specs:
            issues.add("foreign_product_frame", (product_id, frame.key))
            continue
        if view_id not in specs[product_id][0]:
            issues.add("unexpected_view", (product_id, view_id, frame.key))
            continue
        views = by_product[product_id]
        if view_id in views:
            issues.add("duplicate_view", (product_id, view_id, frame.key))
        else:
            views[view_id] = frame.key

    for product_id, (required_views, _) in specs.items():
        for view_id in required_views - by_product[product_id].keys():
            issues.add("missing_view", (product_id, view_id))

    seen: set[tuple[str, str]] = set()
    decisions: dict[str, str] = {}
    for result in results:
        pair = (result.product_id, result.consumer)
        if pair in seen:
            issues.add("duplicate_product_result", pair)
        else:
            seen.add(pair)
        if result.status not in _PRODUCT_TERMINAL:
            issues.add("invalid_product_status", (pair, result.status))
        if result.product_id not in specs:
            issues.add("foreign_product_result", pair)
            continue
        if result.consumer not in specs[result.product_id][1]:
            issues.add("unexpected_product_consumer", pair)
        elif result.status in _PRODUCT_TERMINAL:
            action = "pass" if result.status in {"pass", "accepted"} else "reject"
            previous = decisions.setdefault(result.product_id, action)
            if previous != action:
                issues.add("conflicting_product_decision", pair)
        expected = set(by_product[result.product_id].values())
        if len(result.frames) != len(expected) or set(result.frames) != expected:
            issues.add("invalid_product_provenance", pair)
    for product_id, (_, consumers) in specs.items():
        for consumer in consumers:
            if (product_id, consumer) not in seen:
                issues.add("missing_product_result", (product_id, consumer))
    return product_count, len(results)


def audit_results(
    inputs: Iterable[FrameInput],
    results: Iterable[FrameResult],
    *,
    required_consumers: Mapping[str, Collection[str]],
    drained: bool,
    products: Iterable[ProductInput] = (),
    product_results: Iterable[ProductResult] = (),
    require_products: bool = False,
) -> AuditReport:
    """Reconcile complete finite observations independently of arrival order.

    Each mandatory frame consumer must report exactly one terminal result for
    every accepted source key. The adapter must translate actual statuses into
    the terminal vocabulary above while preserving any not_inspected/suspect/
    timeout states. A code read failure can be a valid completed frame result.
    Product decisions additionally require exactly the admitted views and all
    associated frame keys. The drained argument is independent evidence supplied
    by the caller that mandatory queues are empty after acceptance ends.
    """
    required = {source: _named_set(consumers) for source, consumers in required_consumers.items()}
    if any(not isinstance(source, str) or not source.strip() for source in required):
        raise ValueError("required source names must be nonempty strings")
    issues = _Issues()
    if not required:
        issues.add("empty_required_sources", "no mandatory source-to-consumer mapping")
    if drained is not True:
        issues.add("not_drained", "mandatory queues were not confirmed empty")
    frames, input_count, result_count = _audit_frames(inputs, results, required, issues)
    product_count, product_result_count = _audit_products(frames, products, product_results, require_products, issues)
    return AuditReport(
        input_count,
        result_count,
        product_count,
        product_result_count,
        dict(issues.counts),
        {name: tuple(examples) for name, examples in issues.examples.items()},
    )

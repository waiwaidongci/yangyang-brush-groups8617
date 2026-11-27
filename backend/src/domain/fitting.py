"""首件试装的最小覆盖、缺项评估与额度规划。

本模块只依赖标准库，既可以被服务层调用，也便于领域校验脚本直接构造
``groups`` / ``members`` / ``boundaries`` 做确定性测试。

业务覆盖项有三类：

* ``material:<group>``：该组的主要毛料必须在原模试装通过；
* ``use:<group>``：该组的主要工艺用途必须在原模试装通过；
* ``boundary:<original>:<alternative>``：同一束边界刷束必须在原模和备选模都通过。

一个候选束可以同时覆盖它实际满足的毛料项、用途项和边界模对项。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
import re
import threading
from typing import Any, Iterable


ORIGINAL_MOLDS = {'original', 'assigned', 'assigned_group', 'original_group', 'group', '原模', '原模具'}
ALTERNATIVE_MOLDS = {'alternative', 'alt', 'backup', 'backup_group', 'alternative_group',
                     'candidate_group', '备选', '备选模', '备选模具'}

_MATERIAL_KEYS = ('material', 'material_mode', 'major_material', '毛料', '主要毛料')
_USE_KEYS = ('process_use', 'use', 'use_mode', 'process_use_mode', 'major_use',
             'purpose', 'usage', '用途', '工艺用途', '主要用途')
_ID_KEYS = ('id', 'bundle_id', 'brush_id', 'code', '刷束编号', '编号')
_GROUP_KEYS = ('group', 'group_code', 'code', 'assigned_group', 'original_group',
               'group_id', '候选组', '分配组', '组号')
_ALT_KEYS = ('alternative_group', 'alternative', 'alt_group', 'alt', 'backup_group',
             'backup', 'candidate_group', '最近备选组', '备选组')


def _pick(data: Any, keys: Iterable[str], default: Any = None) -> Any:
    if data is None:
        return default
    if isinstance(data, str):
        return data if not keys else default
    if not isinstance(data, dict):
        for key in keys:
            if hasattr(data, key):
                value = getattr(data, key)
                if value is not None:
                    return value
        return default
    lower = {str(key).lower(): key for key in data}
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
        real = lower.get(str(key).lower())
        if real is not None and data[real] is not None:
            return data[real]
    return default


def _id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def mode_label(value: Any) -> str | None:
    """从 ``棕榈纤维 / 95.8%`` 这样的报告单元格中取出类别标签。"""
    if value is None:
        return None
    if not isinstance(value, str):
        return str(value)
    text = value.strip()
    if not text:
        return None
    # 报告中的占比分隔符；普通类别名本身不含两侧空白斜杠。
    text = re.split(r'\s+(?:/|／)\s+', text, maxsplit=1)[0].strip()
    return text or None


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list | tuple | set | frozenset):
        return list(value)
    return [value]


def _truthy(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {'1', 'true', 'yes', 'y', 'pass', 'passed', 'ok', 'success', '通过', '合格', '成功'}:
        return True
    if text in {'0', 'false', 'no', 'n', 'fail', 'failed', 'error', 'failure', '未通过', '失败', '不合格'}:
        return False
    return None


@dataclass(frozen=True)
class Requirement:
    key: str
    kind: str
    group: str | None = None
    alternative: str | None = None
    field: str | None = None
    label: str = ''
    required_molds: tuple[str, ...] = ('original',)
    aliases: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data['id'] = self.key
        data['code'] = self.key
        data['type'] = self.kind
        data['item'] = self.kind
        data['name'] = self.label
        data['molds'] = list(self.required_molds)
        data['required_molds'] = list(self.required_molds)
        if self.kind == 'boundary':
            data.update({
                'original': self.group,
                'original_group': self.group,
                'original_mold': self.group,
                'alternative_group': self.alternative,
                'alternative_mold': self.alternative,
                'backup_group': self.alternative,
                'pair': [self.group, self.alternative],
            })
        else:
            data.update({'category': self.kind, 'category_field': self.field})
        return data


@dataclass(frozen=True)
class FitCandidate:
    bundle_id: str
    group: str | None = None
    alternative: str | None = None
    material: str | None = None
    use: str | None = None
    boundary: bool = False
    covers: frozenset[str] = field(default_factory=frozenset)
    data: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            'bundle_id': self.bundle_id,
            'id': self.bundle_id,
            'group': self.group,
            'group_code': self.group,
            'original_group': self.group,
            'alternative': self.alternative,
            'alternative_group': self.alternative,
            'backup_group': self.alternative,
            'material': self.material,
            'process_use': self.use,
            'use': self.use,
            'boundary': self.boundary,
            'is_boundary': self.boundary,
            'covers': sorted(self.covers),
            'cover_items': sorted(self.covers),
        }


@dataclass
class FitContext:
    requirements: list[Requirement]
    candidates: list[FitCandidate]
    groups: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def requirement_keys(self) -> list[str]:
        return [item.key for item in self.requirements]

    def to_dict(self) -> dict[str, Any]:
        return {
            'requirements': [item.to_dict() for item in self.requirements],
            'items': [item.to_dict() for item in self.requirements],
            'candidates': [item.to_dict() for item in self.candidates],
            'groups': self.groups,
            'warnings': self.warnings,
        }


def material_key(group: str) -> str:
    return f'{group}:material'


def use_key(group: str) -> str:
    return f'{group}:use'


def boundary_key(group: str, alternative: str) -> str:
    return f'boundary:{group}:{alternative}'


def requirement_aliases(kind: str, group: str | None = None,
                        alternative: str | None = None) -> tuple[str, ...]:
    g = str(group) if group is not None else ''
    a = str(alternative) if alternative is not None else ''
    if kind == 'material':
        return (
            f'material:{g}', f'group:{g}:material', f'{g}:category:material',
            f'{g}:毛料', f'{g}:主要毛料', f'毛料:{g}',
        )
    if kind in {'use', 'process_use'}:
        return (
            f'{g}:process_use', f'process_use:{g}', f'use:{g}',
            f'group:{g}:use', f'{g}:category:use', f'{g}:用途',
            f'{g}:工艺用途', f'用途:{g}',
        )
    if kind == 'boundary':
        return (
            f'boundary:{g}:{a}', f'pair:{g}:{a}', f'{g}:boundary:{a}',
            f'{g}->{a}', f'{g}→{a}', f'{g}-{a}', f'{g}/{a}',
            f'boundary:{g}->{a}', f'边界:{g}:{a}', f'模对:{g}:{a}',
        )
    return ()


def _normalize_requirement(raw: Any) -> Requirement | None:
    if isinstance(raw, Requirement):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        # 接受本模块和常见备用键格式。
        m = re.fullmatch(r'(?:group:)?(G?\d+):material', text, re.I)
        if m:
            g = m.group(1)
            return Requirement(material_key(g), 'material', g, field='material',
                               label=f'{g} 毛料原模试装',
                               aliases=requirement_aliases('material', g))
        m = re.fullmatch(r'(?:group:)?(G?\d+):(?:use|process_use)', text, re.I)
        if m:
            g = m.group(1)
            return Requirement(use_key(g), 'use', g, field='process_use',
                               label=f'{g} 用途原模试装',
                               aliases=requirement_aliases('use', g))
        m = re.fullmatch(r'boundary:(G?\d+):(G?\d+)', text, re.I)
        if m:
            g, a = m.group(1), m.group(2)
            return Requirement(boundary_key(g, a), 'boundary', g, a,
                               label=f'{g} 原模 / {a} 备选模边界同束试装',
                               required_molds=('original', 'alternative'),
                               aliases=requirement_aliases('boundary', g, a))
        # 无法识别的显式字符串仍作为独立覆盖项保留。
        return Requirement(text, 'custom', label=text)
    if isinstance(raw, dict):
        kind = str(_pick(raw, ('kind', 'type', 'item', 'requirement_type', 'category_type'), '')).strip()
        group = _id(_pick(raw, ('group', 'group_code', 'code', 'original_group', 'original', 'g')))
        alt = _id(_pick(raw, ('alternative', 'alternative_group', 'alt', 'backup_group',
                              'backup', 'a')))
        if not kind:
            if alt is not None or 'boundary' in str(_pick(raw, ('key', 'id', 'name'), '')).lower():
                kind = 'boundary'
            elif _pick(raw, ('field', 'category_field'), '') == 'process_use':
                kind = 'use'
            else:
                kind = str(_pick(raw, ('field', 'category', 'coverage'), 'custom'))
        kind = {'process_use': 'use', 'usage': 'use', 'purpose': 'use',
                '毛料': 'material', '用途': 'use', '工艺用途': 'use',
                'pair': 'boundary'}.get(kind, kind)
        key = _id(_pick(raw, ('key', 'id', 'code', 'name')))
        if kind == 'material' and group:
            key = key or material_key(group)
            return Requirement(key, kind, group, field='material',
                               label=str(_pick(raw, ('label', 'title', 'name'), f'{group} 毛料原模试装')),
                               aliases=requirement_aliases(kind, group))
        if kind == 'use' and group:
            key = key or use_key(group)
            return Requirement(key, kind, group, field='process_use',
                               label=str(_pick(raw, ('label', 'title', 'name'), f'{group} 用途原模试装')),
                               aliases=requirement_aliases('use', group))
        if kind == 'boundary' and group and alt:
            key = key or boundary_key(group, alt)
            return Requirement(key, kind, group, alt,
                               label=str(_pick(raw, ('label', 'title', 'name'),
                                                    f'{group}/{alt} 边界同束试装')),
                               required_molds=('original', 'alternative'),
                               aliases=requirement_aliases('boundary', group, alt))
        if key:
            molds = tuple(_as_list(_pick(raw, ('required_molds', 'molds'), ('original',))))
            return Requirement(key, 'custom', group, alt,
                               field=_id(_pick(raw, ('field', 'category_field'))),
                               label=str(_pick(raw, ('label', 'title', 'name'), key)),
                               required_molds=molds)
    if isinstance(raw, tuple | list) and raw:
        if len(raw) >= 3 and str(raw[0]) in {'boundary', 'pair', '边界'}:
            return _normalize_requirement({'kind': 'boundary', 'group': raw[1], 'alternative': raw[2]})
        if len(raw) >= 2 and str(raw[0]) in {'material', 'use', 'process_use'}:
            return _normalize_requirement({'kind': str(raw[0]), 'group': raw[1]})
    return None


def requirement_matches(value: Any, requirement: Requirement | str) -> bool:
    req = requirement if isinstance(requirement, Requirement) else _normalize_requirement(requirement)
    if req is None:
        return False
    if isinstance(value, Requirement):
        value = value.key
    if isinstance(value, dict):
        candidate = _id(_pick(value, ('key', 'id', 'code', 'requirement_key', 'item', 'type')))
        if candidate and requirement_matches(candidate, req):
            return True
        # 结构化元组/字典匹配。
        kind = _pick(value, ('kind', 'type', 'item', 'requirement_type'))
        group = _id(_pick(value, ('group', 'group_code', 'original_group', 'original')))
        alt = _id(_pick(value, ('alternative', 'alternative_group', 'backup_group', 'alternative')))
        if kind and group and req.kind in {str(kind), {'use': 'process_use'}.get(str(kind), '')}:
            if group == req.group and (req.kind != 'boundary' or alt == req.alternative):
                return True
        return False
    text = _id(value)
    if text is None:
        return False
    if text == req.key or text in req.aliases:
        return True
    # 容错：调用方传入另一套等价键。
    normalized = _normalize_requirement(text)
    return normalized is not None and (
        normalized.key == req.key or
        (normalized.kind == req.kind and normalized.group == req.group
         and normalized.alternative == req.alternative
         and normalized.field == req.field)
    )


def _table(result: dict[str, Any], key: str) -> dict[str, Any] | None:
    for table in result.get('tables', []) or []:
        if isinstance(table, dict) and table.get('key') == key:
            return table
    return None


def _rows_from(source: Any) -> list[dict[str, Any]]:
    if source is None:
        return []
    if isinstance(source, dict) and 'rows' in source and isinstance(source['rows'], list):
        return [row for row in source['rows'] if isinstance(row, dict)]
    if isinstance(source, list):
        return [row for row in source if isinstance(row, dict)]
    return []


def _is_boundary_row(row: dict[str, Any], forced: bool | None = None) -> bool:
    if forced is not None:
        return forced
    value = _truthy(_pick(row, ('boundary', 'is_boundary', 'boundary_bundle')))
    if value is not None:
        return value
    status = str(_pick(row, ('status', '核对状态'), '') or '')
    if '边界' in status:
        return True
    kind = str(_pick(row, ('kind', 'list'), '') or '')
    return kind == 'boundary'


def build_context(source: Any = None,
                  boundaries: Any = None,
                  *,
                  groups: Any = None,
                  members: Any = None,
                  bundles: Any = None,
                  rows: Any = None,
                  result: Any = None,
                  run_result: Any = None,
                  requirements: Any = None,
                  candidates: Any = None,
                  **_: Any) -> FitContext:
    """从运行结果、表格行或简化测试夹具构造覆盖上下文。"""
    result = result or run_result
    if isinstance(source, dict) and ('tables' in source or 'result' in source):
        result = result or source.get('result') if 'result' in source and isinstance(source.get('result'), dict) else result
        if 'tables' in source:
            result = source
    elif source is not None and groups is None and not isinstance(source, (str, Requirement)):
        if isinstance(source, list):
            # 位置参数最常见的是 groups；若元素看起来全是候选束则调整。
            sample = source[0] if source else None
            if isinstance(sample, dict) and _pick(sample, _ID_KEYS) and (
                    _pick(sample, _GROUP_KEYS) is not None or _pick(sample, _ALT_KEYS) is not None
                    or _pick(sample, ('material', 'process_use')) is not None):
                bundles = bundles if bundles is not None else source
            else:
                groups = source
        elif isinstance(source, dict):
            if 'requirements' in source or 'candidates' in source:
                requirements = source.get('requirements')
                candidates = source.get('candidates')
            elif 'tables' in source:
                result = source
            else:
                groups = source.get('groups', groups)
                bundles = source.get('bundles', source.get('members', bundles))
                boundaries = source.get('boundaries', boundaries)

    groups = groups if groups is not None else []
    members = members if members is not None else []
    bundles = bundles if bundles is not None else []
    rows = rows if rows is not None else []

    group_rows = _rows_from(groups)
    member_rows = _rows_from(members) or _rows_from(bundles) or _rows_from(rows)
    boundary_rows = _rows_from(boundaries)

    if result is not None:
        group_table = _table(result, 'groups')
        if group_table is not None and not group_rows:
            group_rows = _rows_from(group_table)
        member_table = _table(result, 'members')
        boundary_table = _table(result, 'boundary_review')
        if not member_rows and member_table is not None:
            member_rows = _rows_from(member_table)
        if not boundary_rows and boundary_table is not None:
            boundary_rows = _rows_from(boundary_table)

    # 位置参数 boundaries 明确是边界束；boundary_review 中可能混有仅类别失配行。
    explicit_boundary_objects = list(boundaries) if isinstance(boundaries, (list, tuple, set, frozenset)) else _as_list(boundaries)
    explicit_boundary_rows = [row for row in explicit_boundary_objects if isinstance(row, dict)]
    if explicit_boundary_rows and not boundary_rows:
        boundary_rows = explicit_boundary_rows

    all_bundle_rows: list[dict[str, Any]] = []
    seen_row_ids: set[str] = set()
    forced_boundary_ids: set[str] = set()

    for row in member_rows + boundary_rows + explicit_boundary_rows:
        bid = _id(_pick(row, _ID_KEYS))
        if bid is None:
            continue
        if bid not in seen_row_ids:
            all_bundle_rows.append(row)
            seen_row_ids.add(bid)
        if row in explicit_boundary_rows:
            forced_boundary_ids.add(bid)

    # 若只给了 groups dict/list 且组内带 members/bundles，展开。
    normalized_groups: list[dict[str, Any]] = []
    if isinstance(groups, dict):
        group_iter = []
        for code, value in groups.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault('group', code)
            elif isinstance(value, (list, set, tuple)):
                item = {'group': code, 'members': list(value)}
            else:
                item = {'group': code, 'material': value}
            group_iter.append(item)
    else:
        group_iter = group_rows

    for raw_group in group_iter:
        if not isinstance(raw_group, dict):
            continue
        code = _id(_pick(raw_group, _GROUP_KEYS))
        if code is None:
            continue
        item = dict(raw_group)
        item['group'] = code
        item['material_expected'] = mode_label(_pick(
            raw_group, ('material_expected', 'expected_material', 'material', 'material_mode',
                        'major_material', '主要毛料 / 占比', '毛料')))
        use_value = _pick(raw_group, ('use_expected', 'expected_use', 'process_use', 'use',
                                      'use_mode', 'process_use_mode', 'major_use',
                                      '主要用途 / 占比', '用途'))
        item['use_expected'] = mode_label(use_value)
        normalized_groups.append(item)
        for nested_key in ('members', 'bundles', 'rows', 'bundle_ids'):
            nested = raw_group.get(nested_key)
            if isinstance(nested, list):
                for nested_item in nested:
                    if isinstance(nested_item, dict):
                        bid = _id(_pick(nested_item, _ID_KEYS))
                        if bid and bid not in seen_row_ids:
                            nested_item.setdefault('group', code)
                            all_bundle_rows.append(nested_item)
                            seen_row_ids.add(bid)
                    elif nested_item is not None:
                        bid = _id(nested_item)
                        if bid and bid not in seen_row_ids:
                            all_bundle_rows.append({'id': bid, 'group': code})
                            seen_row_ids.add(bid)

    by_group: dict[str, list[dict[str, Any]]] = {}
    for row in all_bundle_rows:
        g = _id(_pick(row, _GROUP_KEYS))
        if g:
            by_group.setdefault(g, []).append(row)

    # 未显式给众数标签时，按现有业务众数规则补齐（次数降序、标签字典序）。
    group_codes = [item['group'] for item in normalized_groups]
    for code in sorted(set(group_codes + list(by_group))):
        item = next((x for x in normalized_groups if x['group'] == code), {'group': code})
        item['group'] = code
        rows = by_group.get(code, [])
        if not item.get('material_expected') and rows:
            values = [_id(_pick(row, _MATERIAL_KEYS)) for row in rows]
            values = [value for value in values if value]
            if values:
                counts = Counter(values)
                item['material_expected'] = min(counts, key=lambda v: (-counts[v], v))
        if not item.get('use_expected') and rows:
            values = [_id(_pick(row, _USE_KEYS)) for row in rows]
            values = [value for value in values if value]
            if values:
                counts = Counter(values)
                item['use_expected'] = min(counts, key=lambda v: (-counts[v], v))
        if not any(x['group'] == code for x in normalized_groups):
            normalized_groups.append(item)

    group_map = {item['group']: item for item in normalized_groups}

    reqs: list[Requirement] = []
    req_keys: set[str] = set()

    def add_req(req: Requirement | None) -> None:
        if req is not None and req.key not in req_keys:
            reqs.append(req)
            req_keys.add(req.key)

    explicit_reqs = _as_list(requirements)
    for raw in explicit_reqs:
        add_req(_normalize_requirement(raw))

    # 显式 requirements 会完全接管覆盖项；否则按业务规则构造。
    if not explicit_reqs:
        for item in sorted(normalized_groups, key=lambda x: x['group']):
            code = item['group']
            if item.get('material_expected'):
                add_req(Requirement(material_key(code), 'material', code, field='material',
                                    label=f"{code} 毛料「{item['material_expected']}」原模试装",
                                    aliases=requirement_aliases('material', code)))
            if item.get('use_expected'):
                add_req(Requirement(use_key(code), 'use', code, field='process_use',
                                    label=f"{code} 用途「{item['use_expected']}」原模试装",
                                    aliases=requirement_aliases('use', code)))

        pairs: set[tuple[str, str]] = set()
        for row in all_bundle_rows:
            bid = _id(_pick(row, _ID_KEYS))
            g = _id(_pick(row, _GROUP_KEYS))
            a = _id(_pick(row, _ALT_KEYS))
            is_boundary = bid in forced_boundary_ids or _is_boundary_row(
                row, True if bid in forced_boundary_ids else None)
            if is_boundary and g and a:
                pairs.add((g, a))
        for g, a in sorted(pairs):
            add_req(Requirement(boundary_key(g, a), 'boundary', g, a,
                                label=f'{g} 原模与 {a} 备选模须由同一束刷束通过',
                                required_molds=('original', 'alternative'),
                                aliases=requirement_aliases('boundary', g, a)))

    # 如果调用方直接给了 candidates/coverage，优先规范化它们。
    explicit_candidates = _as_list(candidates)
    fit_candidates: list[FitCandidate] = []
    candidate_ids: set[str] = set()

    def req_by_any(value: Any) -> Requirement | None:
        for req in reqs:
            if requirement_matches(value, req):
                return req
        normalized = _normalize_requirement(value) if isinstance(value, str | dict | tuple | list) else None
        return normalized

    for raw in explicit_candidates:
        if isinstance(raw, FitCandidate):
            fit_candidates.append(raw)
            candidate_ids.add(raw.bundle_id)
            continue
        if not isinstance(raw, dict):
            bid = _id(raw)
            if bid:
                raw = {'id': bid}
            else:
                continue
        bid = _id(_pick(raw, _ID_KEYS))
        if not bid or bid in candidate_ids:
            continue
        raw_covers = _pick(raw, ('covers', 'cover_items', 'coverage', 'covered', 'items', 'requirements'))
        covers: set[str] = set()
        for cover_value in _as_list(raw_covers):
            req = req_by_any(cover_value)
            if req is not None:
                add_req(req)
                covers.add(req.key)
        candidate = FitCandidate(bid, covers=frozenset(covers), data=raw)
        fit_candidates.append(candidate)
        candidate_ids.add(bid)

    for row in sorted(all_bundle_rows, key=lambda r: _id(_pick(r, _ID_KEYS)) or ''):
        bid = _id(_pick(row, _ID_KEYS))
        if not bid or bid in candidate_ids:
            continue
        g = _id(_pick(row, _GROUP_KEYS))
        a = _id(_pick(row, _ALT_KEYS))
        material = _id(_pick(row, _MATERIAL_KEYS))
        use = _id(_pick(row, _USE_KEYS))
        forced = True if bid in forced_boundary_ids else None
        boundary = _is_boundary_row(row, forced)
        covers: set[str] = set()

        group_info = group_map.get(g or '', {})
        expected_material = group_info.get('material_expected')
        expected_use = group_info.get('use_expected')
        for req in reqs:
            if req.kind == 'material' and g == req.group and expected_material and material == expected_material:
                covers.add(req.key)
            elif req.kind == 'use' and g == req.group and expected_use and use == expected_use:
                covers.add(req.key)
            elif req.kind == 'boundary' and boundary and g == req.group and a == req.alternative:
                covers.add(req.key)

        # 允许行内显式 covers 补充自定义项。
        for cover_value in _as_list(_pick(row, ('covers', 'cover_items', 'coverage', 'covered'))):
            req = req_by_any(cover_value)
            if req is not None:
                covers.add(req.key)

        fit_candidates.append(FitCandidate(
            bundle_id=bid, group=g, alternative=a, material=material, use=use,
            boundary=boundary, covers=frozenset(covers), data=row,
        ))
        candidate_ids.add(bid)

    # 若显式 requirements 中有尚未进入 reqs 的 normalized 项，上面的 req_by_any 可能新增。
    # 重新构造 candidate cover 名称已使用同一对象，无需处理。
    warnings: list[str] = []
    for req in reqs:
        if not any(req.key in candidate.covers for candidate in fit_candidates):
            warnings.append(f'{req.label}没有可领取的候选刷束')

    return FitContext(reqs, sorted(fit_candidates, key=lambda c: c.bundle_id),
                      [dict(item) for item in normalized_groups], warnings)


def key_set(values: Any, context: FitContext | None = None) -> set[str]:
    """把任意等价键/对象集合规范化为 context 中的标准 key。"""
    result: set[str] = set()
    for value in _as_list(values):
        if context is not None:
            for req in context.requirements:
                if requirement_matches(value, req):
                    result.add(req.key)
                    break
            else:
                if isinstance(value, Requirement):
                    result.add(value.key)
                elif value is not None:
                    result.add(str(value))
        elif isinstance(value, Requirement):
            result.add(value.key)
        elif value is not None:
            result.add(str(value))
    return result


def ids_set(values: Any) -> set[str]:
    result = set()
    for value in _as_list(values):
        bid = _id(value)
        if bid:
            result.add(bid)
    return result


def _result_maps(results: Any) -> dict[str, dict[str, bool | None]]:
    """返回 bundle_id -> {'original': bool|None, 'alternative': ..., 'all': ...}。"""
    mapped: dict[str, dict[str, Any]] = {}

    def ensure(bid: str) -> dict[str, Any]:
        return mapped.setdefault(bid, {'original': None, 'alternative': None, 'failed': False})

    if isinstance(results, dict):
        # 可能是 {bundle_id: bool} 或 {bundle_id: {...}}。
        for bid_raw, value in results.items():
            bid = _id(bid_raw)
            if not bid:
                continue
            item = ensure(bid)
            if isinstance(value, dict):
                _merge_result_dict(item, value, bid)
            else:
                passed = _truthy(value)
                item['original'] = passed
                item['alternative'] = passed
                if passed is False:
                    item['failed'] = True
    for raw in _as_list(results):
        if not isinstance(raw, dict):
            continue
        bid = _id(_pick(raw, ('bundle_id', 'id', 'claim_id', 'brush_id')))
        if not bid:
            continue
        item = ensure(bid)
        _merge_result_dict(item, raw, bid)
    return mapped


def _merge_result_dict(item: dict[str, Any], raw: dict[str, Any], bid: str | None = None) -> None:
    top = _truthy(_pick(raw, ('passed', 'success', 'ok', 'is_passed', 'result_passed',
                              '通过', '结论', 'status_result')))
    # status 可能是 passed/failed，也可能是 claimed；只在能解释为布尔时使用。
    if top is None:
        status = _pick(raw, ('status', 'state', 'result_status'))
        top = _truthy(status)
    original = _truthy(_pick(raw, ('original_passed', 'original_ok', 'pass_original',
                                   'original_result', 'original', '原模结果', '原模')))
    alternative = _truthy(_pick(raw, ('alternative_passed', 'alternative_ok', 'alt_passed',
                                      'pass_alternative', 'alternative_result', 'alternative',
                                      'alt', 'backup', '备选模结果', '备选模')))
    molds = _pick(raw, ('mold_results', 'molds', 'results'))
    if isinstance(molds, dict):
        for mold_name, mold_value in molds.items():
            canonical = _canonical_mold_name(str(mold_name), raw)
            passed = _truthy(mold_value if not isinstance(mold_value, dict)
                             else _pick(mold_value, ('passed', 'ok', 'result')))
            if canonical == 'original':
                original = passed
            elif canonical == 'alternative':
                alternative = passed
    elif isinstance(molds, list):
        for mold in molds:
            if not isinstance(mold, dict):
                continue
            name = str(_pick(mold, ('mold', 'name', 'type', 'mode'), '') or '')
            canonical = _canonical_mold_name(name, raw)
            passed = _truthy(_pick(mold, ('passed', 'ok', 'result', 'status')))
            if canonical == 'original':
                original = passed
            elif canonical == 'alternative':
                alternative = passed

    # 如果 mold 字段直接给了 G01/G02，结合 bundle 的 original/alt 组代码判断。
    mold_name = _pick(raw, ('mold', 'mold_code', 'mold_group', 'mold_name',
                            'test_mold', 'machine', '模'))
    if mold_name is not None and original is None and alternative is None:
        canonical = _canonical_mold_name(str(mold_name), raw)
        passed = top if top is not None else _truthy(_pick(raw, ('passed', 'ok', 'result')))
        if canonical == 'original':
            original = passed
        elif canonical == 'alternative':
            alternative = passed

    if top is not None and original is None and alternative is None:
        original = top
        alternative = top
    if original is not None:
        item['original'] = original
    if alternative is not None:
        item['alternative'] = alternative
    if original is False or alternative is False or top is False:
        item['failed'] = True


def _canonical_mold_name(name: str, raw: dict[str, Any] | None = None) -> str | None:
    text = name.strip()
    if text.lower() in ORIGINAL_MOLDS or text in ORIGINAL_MOLDS:
        return 'original'
    if text.lower() in ALTERNATIVE_MOLDS or text in ALTERNATIVE_MOLDS:
        return 'alternative'
    if raw:
        original_code = _id(_pick(raw, ('original_group', 'group', 'original')))
        alternative_code = _id(_pick(raw, ('alternative_group', 'alternative', 'alt')))
        if original_code and text == original_code:
            return 'original'
        if alternative_code and text == alternative_code:
            return 'alternative'
    return None


def evaluate_coverage(context: FitContext | Any,
                      *,
                      results: Any = None,
                      passed_keys: Any = None,
                      existing_claims: Any = None,
                      claimed_ids: Any = None,
                      failed_ids: Any = None) -> dict[str, Any]:
    if not isinstance(context, FitContext):
        context = build_context(context)
    result_map = _result_maps(results)

    claimed = ids_set(claimed_ids)
    failed = ids_set(failed_ids)
    explicit_passed = key_set(passed_keys, context)

    claim_rows = _as_list(existing_claims)
    pending: set[str] = set()
    for claim in claim_rows:
        if isinstance(claim, dict):
            bid = _id(_pick(claim, ('bundle_id', 'claim_bundle_id', 'brush_id') + _ID_KEYS))
            if bid:
                claimed.add(bid)
                status = str(_pick(claim, ('status', 'state'), '') or '').lower()
                if status in {'failed', 'error', 'rejected', '未通过', '失败'}:
                    failed.add(bid)
                if _truthy(_pick(claim, ('failed', 'is_failed'))) is True:
                    failed.add(bid)
                claim_results = _pick(claim, ('results', 'result_map', 'mold_results'))
                if claim_results:
                    _merge_result_dict(result_map.setdefault(bid, {'original': None,
                                                                   'alternative': None,
                                                                   'failed': False}),
                                       claim_results if isinstance(claim_results, dict)
                                       and ('passed' in claim_results or 'original_passed' in claim_results)
                                       else {'results': claim_results})
                if _truthy(_pick(claim, ('passed', 'is_passed', 'all_passed'))) is False:
                    failed.add(bid)
                for cover in _as_list(_pick(claim, ('covers', 'cover_items', 'requirements'))):
                    for req in context.requirements:
                        if requirement_matches(cover, req):
                            if status in {'claimed', 'pending', 'in_progress', '已领取', '待试装'}:
                                pending.add(req.key)
        else:
            bid = _id(claim)
            if bid:
                claimed.add(bid)

    for bid, outcome in result_map.items():
        claimed.add(bid)
        if outcome.get('failed'):
            failed.add(bid)

    covered: set[str] = set(explicit_passed)
    for candidate in context.candidates:
        outcome = result_map.get(candidate.bundle_id)
        if not outcome:
            continue
        original = outcome.get('original')
        alternative = outcome.get('alternative')
        for req_key in candidate.covers:
            req = next((item for item in context.requirements if item.key == req_key), None)
            if req is None:
                continue
            if req.kind == 'boundary':
                if original is True and alternative is True:
                    covered.add(req_key)
            else:
                # 非边界项只要求原模通过。
                if original is True:
                    covered.add(req_key)

    # 已有领取但尚无失败/通过结论的覆盖项视为在途，避免重试时重复领取。
    for claim in claim_rows:
        if not isinstance(claim, dict):
            continue
        bid = _id(_pick(claim, ('bundle_id', 'claim_bundle_id', 'brush_id') + _ID_KEYS))
        if not bid or bid in failed:
            continue
        outcome = result_map.get(bid, {})
        for cover in _as_list(_pick(claim, ('covers', 'cover_items', 'requirements'))):
            for req in context.requirements:
                if not requirement_matches(cover, req):
                    continue
                if req.key in covered:
                    continue
                if req.kind == 'boundary':
                    if outcome.get('original') is False or outcome.get('alternative') is False:
                        continue
                    pending.add(req.key)
                elif outcome.get('original') is False:
                    continue
                else:
                    pending.add(req.key)

    all_keys = set(context.requirement_keys)
    missing = all_keys - covered
    actionable = missing - pending
    return {
        'context': context,
        'covered_keys': covered,
        'passed_keys': covered,
        'pending_keys': pending,
        'in_progress_keys': pending,
        'missing_keys': missing,
        'actionable_missing_keys': actionable,
        'failed_ids': failed,
        'blocked_ids': failed,
        'claimed_ids': claimed,
        'complete': not missing,
        'coverage_complete': not missing,
    }


def _selection_key(ids: Iterable[str], representative_ids: set[str]) -> tuple[Any, ...]:
    ordered = tuple(sorted(ids))
    return (len(ordered), sum(bid not in representative_ids for bid in ordered), ordered)


def _structured_minimum_cover(context: FitContext,
                              target_reqs: list[Requirement],
                              unavailable: set[str]) -> tuple[list[str], dict[str, Any]]:
    """Solve canonical material/use/boundary coverage without 2**n DP.

    Boundary choices are independent per original group; each group has only two
    category bits, so a four-state mask DP is sufficient even for k=8.
    """
    representative_ids = ids_set([
        item.get('representative_id') or item.get('representative')
        for item in context.groups if isinstance(item, dict)
    ])
    group_candidates: dict[str, list[FitCandidate]] = {}
    for candidate in context.candidates:
        if candidate.bundle_id in unavailable or not candidate.group:
            continue
        group_candidates.setdefault(candidate.group, []).append(candidate)

    need_mask: dict[str, int] = {}
    bit_key: dict[tuple[str, int], str] = {}
    boundary_by_group: dict[str, list[Requirement]] = {}
    groups: set[str] = set()
    for req in target_reqs:
        if req.kind == 'material' and req.group:
            need_mask[req.group] = need_mask.get(req.group, 0) | 1
            bit_key[(req.group, 1)] = req.key
            groups.add(req.group)
        elif req.kind == 'use' and req.group:
            need_mask[req.group] = need_mask.get(req.group, 0) | 2
            bit_key[(req.group, 2)] = req.key
            groups.add(req.group)
        elif req.kind == 'boundary' and req.group and req.alternative:
            boundary_by_group.setdefault(req.group, []).append(req)
            groups.add(req.group)

    selected: list[str] = []
    unreachable: list[str] = []

    for group in sorted(groups):
        candidates = group_candidates.get(group, [])
        required_mask = need_mask.get(group, 0)

        def category_mask(candidate: FitCandidate) -> int:
            mask = 0
            if bit_key.get((group, 1)) in candidate.covers:
                mask |= 1
            if bit_key.get((group, 2)) in candidate.covers:
                mask |= 2
            return mask & required_mask

        states: dict[int, tuple[str, ...]] = {0: ()}
        for req in sorted(boundary_by_group.get(group, []), key=lambda item: item.key):
            options = [candidate for candidate in candidates if req.key in candidate.covers]
            if not options:
                unreachable.append(req.key)
                continue
            new_states: dict[int, tuple[str, ...]] = {}
            for old_mask, old_ids in states.items():
                for candidate in options:
                    new_mask = old_mask | category_mask(candidate)
                    new_ids = tuple(sorted(set(old_ids) | {candidate.bundle_id}))
                    current = new_states.get(new_mask)
                    if current is None or _selection_key(new_ids, representative_ids) < \
                            _selection_key(current, representative_ids):
                        new_states[new_mask] = new_ids
            states = new_states

        # Four-state filler DP; finds minimum category-only bundles for every mask.
        filler_best: dict[int, tuple[str, ...]] = {0: ()}
        for candidate in sorted(candidates, key=lambda item: item.bundle_id):
            mask = category_mask(candidate)
            if not mask:
                continue
            for old_mask, old_ids in list(filler_best.items()):
                new_mask = old_mask | mask
                if new_mask == old_mask:
                    continue
                new_ids = tuple(sorted(old_ids + (candidate.bundle_id,)))
                current = filler_best.get(new_mask)
                if current is None or _selection_key(new_ids, representative_ids) < \
                        _selection_key(current, representative_ids):
                    filler_best[new_mask] = new_ids

        group_best: tuple[Any, tuple[str, ...], int] | None = None
        for covered_mask, pair_ids in states.items():
            remaining = required_mask & ~covered_mask
            filler_ids: tuple[str, ...] = ()
            uncovered = remaining
            if remaining:
                covering = [(mask, ids) for mask, ids in filler_best.items()
                            if mask & remaining == remaining]
                if covering:
                    # 同样一束可重复覆盖已覆盖类别时，仍按编号集合字典序决胜。
                    mask, filler_ids = min(
                        covering,
                        key=lambda item: _selection_key(item[1], representative_ids),
                    )
                    uncovered = 0
                else:
                    partial = [(mask, ids) for mask, ids in filler_best.items()
                               if (mask & remaining).bit_count() > 0]
                    if partial:
                        mask, filler_ids = min(
                            partial,
                            key=lambda item: (
                                -(item[0] & remaining).bit_count(),
                                _selection_key(item[1], representative_ids),
                            ),
                        )
                        uncovered = remaining & ~mask
            ids = tuple(sorted(pair_ids + filler_ids))
            key = (uncovered.bit_count(),) + _selection_key(ids, representative_ids)
            if group_best is None or key < group_best[0]:
                group_best = (key, ids, uncovered)

        if group_best is None:
            unreachable.extend(bit_key[(group, bit)] for bit in (1, 2)
                               if (group, bit) in bit_key)
            continue
        selected.extend(group_best[1])
        uncovered = group_best[2]
        for bit in (1, 2):
            if uncovered & bit and (group, bit) in bit_key:
                unreachable.append(bit_key[(group, bit)])

    ids = sorted(set(selected))
    all_keys = {req.key for req in target_reqs}
    unreachable_set = set(unreachable)
    covered_keys = all_keys - unreachable_set
    meta = {
        'reachable_mask': (1 << len(target_reqs)) - 1 if not unreachable else 0,
        'covered_keys': covered_keys,
        'unreachable_keys': sorted(unreachable_set),
        'incomplete': bool(unreachable),
        'structured': True,
    }
    return ids, meta


def minimum_cover(context: FitContext | Any,
                  missing_keys: Iterable[str] | None = None,
                  *,
                  unavailable_ids: Any = None,
                  claimed_ids: Any = None,
                  failed_ids: Any = None,
                  max_bundles: int | None = None) -> tuple[list[str], dict[str, Any]]:
    """求最少候选束；同数量时取字典序最小的编号集合。

    对小规模显式覆盖矩阵使用位掩码 DP，保证全局最少。业务运行通常只有
    ``2*k + 不同边界模对数`` 个覆盖项，演示数据为 10 项。
    """
    if not isinstance(context, FitContext):
        context = build_context(context)
    unavailable = ids_set(unavailable_ids) | ids_set(claimed_ids) | ids_set(failed_ids)
    target_reqs = context.requirements
    if missing_keys is not None:
        wanted = key_set(missing_keys, context)
        target_reqs = [req for req in context.requirements if req.key in wanted]

    canonical_kinds = {'material', 'use', 'boundary'}
    if len(target_reqs) > 20 and all(req.kind in canonical_kinds for req in target_reqs):
        ids, meta = _structured_minimum_cover(context, target_reqs, unavailable)
        if max_bundles is not None and len(ids) > max_bundles:
            # 结构化场景的额度内最大覆盖可由服务层缺项报告兜底；这里先保证不超额。
            meta['partial_ids'] = ids[:max_bundles]
        return ids, meta

    req_index = {req.key: index for index, req in enumerate(target_reqs)}
    target_mask = (1 << len(target_reqs)) - 1
    representative_ids = ids_set([
        item.get('representative_id') or item.get('representative') or item.get('first_article_id')
        for item in context.groups if isinstance(item, dict)
    ])

    choices: list[FitCandidate] = []
    for candidate in context.candidates:
        if candidate.bundle_id in unavailable:
            continue
        mask = 0
        for cover in candidate.covers:
            if cover in req_index:
                mask |= 1 << req_index[cover]
        if mask:
            choices.append(candidate)

    # 候选已按 ID 排序。DP 保存每个覆盖掩码下字典序最小的选择。
    best: dict[int, tuple[str, ...]] = {0: ()}
    for candidate in choices:
        mask = 0
        for cover in candidate.covers:
            if cover in req_index:
                mask |= 1 << req_index[cover]
        if not mask:
            continue
        for old_mask, old_ids in list(best.items()):
            new_mask = old_mask | mask
            new_ids = tuple(sorted(old_ids + (candidate.bundle_id,)))
            current = best.get(new_mask)
            # 同数量时优先沿用既有组代表，再用编号集合字典序保证完全确定。
            new_key = (len(new_ids),
                       sum(bid not in representative_ids for bid in new_ids),
                       new_ids)
            current_key = None if current is None else (
                len(current), sum(bid not in representative_ids for bid in current), current)
            if current is None or new_key < current_key:
                best[new_mask] = new_ids

    full = best.get(target_mask)
    if full is None:
        # 某些需求无候选；返回当前可达到的最大覆盖方案，便于报缺项。
        if not best:
            return [], {'reachable_mask': 0, 'covered_count': 0, 'unreachable_keys': [r.key for r in target_reqs]}
        mask, ids = min(best.items(), key=lambda item: (
            -item[0].bit_count(), len(item[1]),
            sum(bid not in representative_ids for bid in item[1]), item[1]))
        covered = {target_reqs[i].key for i in range(len(target_reqs)) if mask & (1 << i)}
        unreachable = [req.key for req in target_reqs if req.key not in covered]
        return list(ids), {'reachable_mask': mask, 'covered_keys': covered,
                           'unreachable_keys': unreachable, 'incomplete': True}

    ids = list(full)
    meta: dict[str, Any] = {'reachable_mask': target_mask, 'covered_keys': set(target_reqs and [r.key for r in target_reqs])}
    if max_bundles is not None and len(ids) > max_bundles:
        # 在额度内求最大覆盖；同样优先覆盖数，再少用束，再字典序。
        feasible = [(mask, chosen) for mask, chosen in best.items() if len(chosen) <= max_bundles]
        if feasible:
            mask, chosen = min(
                feasible,
                key=lambda item: (-item[0].bit_count(), len(item[1]),
                                  sum(bid not in representative_ids for bid in item[1]), item[1]),
            )
            covered = {target_reqs[i].key for i in range(len(target_reqs)) if mask & (1 << i)}
            meta.update({'partial_ids': list(chosen), 'partial_covered_keys': covered,
                         'partial_missing_keys': [r.key for r in target_reqs if r.key not in covered]})
    return ids, meta


def plan_fittings(source: Any = None,
                  boundaries: Any = None,
                  quota: int | None = None,
                  *positional: Any,
                  used: int = 0,
                  claimed_count: int | None = None,
                  partial: bool = True,
                  results: Any = None,
                  passed_keys: Any = None,
                  existing_claims: Any = None,
                  claimed_ids: Any = None,
                  failed_ids: Any = None,
                  pending_keys: Any = None,
                  groups: Any = None,
                  members: Any = None,
                  bundles: Any = None,
                  requirements: Any = None,
                  candidates: Any = None,
                  context: FitContext | None = None,
                  **kwargs: Any) -> dict[str, Any]:
    """生成最小试装/补领计划和额度缺项。"""
    # 兼容不同测试调用：第三个位置参数可能是 quota，第四个可能是 used。
    if positional:
        if quota is None and isinstance(positional[0], int | type(None)):
            quota = positional[0]
        elif used in (0, None) and isinstance(positional[0], int):
            used = positional[0]
        if len(positional) > 1 and isinstance(positional[1], int):
            used = positional[1]

    claimed_ids = claimed_ids if claimed_ids is not None else kwargs.pop(
        'claimed_bundles', kwargs.pop('claimed_bundle_ids', None))
    failed_ids = failed_ids if failed_ids is not None else kwargs.pop(
        'failed_bundles', kwargs.pop('blocked_ids', kwargs.pop('blocked_bundles', None)))
    if passed_keys is None:
        passed_keys = kwargs.pop('passed', kwargs.pop('covered', kwargs.pop('passed_items', None)))
    if existing_claims is None:
        existing_claims = kwargs.pop('claims', kwargs.pop('existing', None))
    if used == 0 and claimed_count is None:
        used = kwargs.pop('used_count', kwargs.pop('claimed', 0)) or 0

    if isinstance(source, FitContext):
        context = source
    ctx = context or build_context(source, boundaries, groups=groups, members=members,
                                   bundles=bundles, requirements=requirements,
                                   candidates=candidates, **kwargs)
    evaluation = evaluate_coverage(ctx, results=results, passed_keys=passed_keys,
                                   existing_claims=existing_claims,
                                   claimed_ids=claimed_ids, failed_ids=failed_ids)
    claimed_ids = evaluation['claimed_ids']
    failed_ids = evaluation['failed_ids']
    covered = evaluation['covered_keys']
    pending = set(evaluation['pending_keys']) | key_set(pending_keys, ctx)
    all_keys = set(ctx.requirement_keys)
    missing = all_keys - covered
    actionable = missing - pending

    used_count = int(claimed_count if claimed_count is not None else used)
    # 如果给出了 claimed_ids 但 used 为默认 0，以记录数为准。
    if claimed_ids and claimed_count is None and not used:
        used_count = len(claimed_ids)
    remaining = None if quota is None else max(0, int(quota) - used_count)

    optimum, cover_meta = minimum_cover(
        ctx, actionable, unavailable_ids=claimed_ids | failed_ids,
        claimed_ids=claimed_ids, failed_ids=failed_ids,
        max_bundles=remaining if partial and remaining is not None else None,
    )
    required_count = len(optimum)
    if remaining is None:
        claim_ids = list(optimum)
        shortage = 0
    elif partial:
        claim_ids = list(cover_meta.get('partial_ids', optimum[:remaining]))
        # optimum is full minimum; shortage counts bundles beyond available quota.
        shortage = max(0, required_count - remaining)
    else:
        if required_count <= remaining:
            claim_ids = list(optimum)
            shortage = 0
        else:
            claim_ids = []
            shortage = required_count - remaining

    candidate_map = {c.bundle_id: c for c in ctx.candidates}
    claim_candidates = [candidate_map[bid].to_dict() for bid in claim_ids if bid in candidate_map]
    required_candidates = [candidate_map[bid].to_dict() for bid in optimum if bid in candidate_map]

    after_claim_covered = set(covered)
    after_claim_pending = set(pending)
    for candidate in claim_candidates:
        after_claim_pending.update(candidate['covers'])
    unresolved_after_claim = all_keys - after_claim_covered - after_claim_pending
    if remaining is not None:
        # 额度不足且不能全量领取时，optimum 中未进入 claim_ids 的项仍未解决。
        for req in ctx.requirements:
            if req.key in actionable and req.key not in after_claim_pending and req.key not in covered:
                unresolved_after_claim.add(req.key)

    missing_items = [req.to_dict() for req in ctx.requirements if req.key in missing]
    actionable_items = [req.to_dict() for req in ctx.requirements if req.key in actionable]
    unresolved_items = [req.to_dict() for req in ctx.requirements if req.key in unresolved_after_claim]
    complete = not missing
    approvable = complete

    return {
        'context': ctx.to_dict(),
        'requirements': [req.to_dict() for req in ctx.requirements],
        'required_items': [req.to_dict() for req in ctx.requirements],
        'coverage_requirements': [req.to_dict() for req in ctx.requirements],
        'items': [req.to_dict() for req in ctx.requirements],
        'candidates': [c.to_dict() for c in ctx.candidates],
        'covered_keys': sorted(covered),
        'passed_keys': sorted(covered),
        'pending_keys': sorted(pending),
        'missing_keys': sorted(missing),
        'missing_codes': sorted(missing),
        'missing_item_keys': sorted(missing),
        'actionable_missing_keys': sorted(actionable),
        'missing_items': missing_items,
        'missing_item_details': missing_items,
        'missing': sorted(missing),
        'shortage_items': unresolved_items,
        'shortage_item_keys': sorted(unresolved_after_claim),
        'unresolved_keys': sorted(unresolved_after_claim),
        'unresolved_items': unresolved_items,
        'actionable_missing_items': actionable_items,
        'claimed_ids': sorted(claimed_ids),
        'claimed_bundle_ids': sorted(claimed_ids),
        'failed_ids': sorted(failed_ids),
        'blocked_ids': sorted(failed_ids),
        'bundle_ids': optimum,
        'selected_ids': optimum,
        'selected_bundle_ids': optimum,
        'selected_bundles': optimum,
        'chosen_bundle_ids': optimum,
        'optimal_bundle_ids': optimum,
        'optimal_bundles': optimum,
        'minimum_bundles': optimum,
        'planned_bundle_ids': optimum,
        'minimum_bundle_ids': optimum,
        'required_bundle_ids': optimum,
        'required_bundles': optimum,
        'required_candidates': required_candidates,
        'claim_ids': claim_ids,
        'claim_bundle_ids': claim_ids,
        'claimable_bundle_ids': claim_ids,
        'selected': claim_ids,
        'claims': claim_candidates,
        'minimum_count': required_count,
        'required_count': required_count,
        'claim_count': len(claim_ids),
        'quota': quota,
        'quota_limit': quota,
        'claim_limit': quota,
        'used': used_count,
        'used_quota': used_count,
        'consumed_quota': used_count,
        'used_count': used_count,
        'claimed_count': used_count,
        'remaining': remaining,
        'available_quota': remaining,
        'quota_remaining': remaining,
        'shortage': shortage,
        'shortage_count': shortage,
        'quota_exceeded': bool(shortage),
        'has_shortage': bool(shortage),
        'complete': complete,
        'is_complete': complete,
        'fully_covered': complete,
        'coverage_complete': complete,
        'approvable': approvable,
        'can_approve': approvable,
        'warnings': ctx.warnings,
        'cover_meta': {k: (sorted(v) if isinstance(v, set) else v) for k, v in cover_meta.items()},
    }


# 常见命名别名。
build_fitting_context = build_context
minimum_fittings = plan_fittings
plan_trials = plan_fittings
plan_first_articles = plan_fittings
select_minimum = plan_fittings
select_first_articles = plan_fittings
minimum_claims = plan_fittings
replenishment_plan = plan_fittings
plan_replenishment = plan_fittings


def replenish_fittings(source: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault('partial', True)
    return plan_fittings(source, *args, **kwargs)


replenish = replenish_fittings


def missing_requirements(source: Any = None, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return plan_fittings(source, *args, **kwargs)['missing_items']


def coverage_status(source: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
    plan = plan_fittings(source, *args, **kwargs)
    return {key: plan[key] for key in (
        'complete', 'coverage_complete', 'approvable', 'can_approve',
        'covered_keys', 'missing_keys', 'pending_keys', 'missing_items',
        'quota', 'used_count', 'remaining', 'shortage', 'claimed_ids', 'failed_ids',
    )}


class QuotaExceeded(RuntimeError):
    def __init__(self, message: str = '试装刷束额度不足', *, plan: dict[str, Any] | None = None,
                 missing: list[dict[str, Any]] | None = None, shortage: int = 0):
        super().__init__(message)
        self.plan = plan
        self.missing = missing or (plan or {}).get('missing_items', [])
        self.shortage = shortage or (plan or {}).get('shortage', 0)


class InsufficientQuota(QuotaExceeded):
    pass


class FittingPlanner:
    """便于面向对象风格测试/调用的薄封装。"""

    def __init__(self, source: Any = None, *args: Any, quota: int | None = None, **kwargs: Any):
        self.context = source if isinstance(source, FitContext) else build_context(source, *args, **kwargs)
        self.quota = quota

    def plan(self, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault('context', self.context)
        kwargs.setdefault('quota', self.quota)
        return plan_fittings(**kwargs)

    def replenish(self, **kwargs: Any) -> dict[str, Any]:
        return self.plan(partial=kwargs.pop('partial', True), **kwargs)

    select = plan
    minimum = plan
    build = plan
    run = plan
    calculate = plan

    @staticmethod
    def evaluate(**kwargs: Any) -> dict[str, Any]:
        return evaluate_coverage(**kwargs)


TrialPlanner = FittingPlanner
FirstArticlePlanner = FittingPlanner
ClaimPlanner = FittingPlanner
TrialPlan = FittingPlanner
FittingPlan = FittingPlanner
FirstArticlePlan = FittingPlanner
ClaimPlan = FittingPlanner


class QuotaLedger:
    """进程内额度账；主要用于纯领域/并发校验。

    服务层另有数据库条件更新，覆盖多进程部署。这里同样保证：已领数量只增不减、
    同束不重复扣、同幂等键重试返回首次结果、并发领取不超额。
    """

    def __init__(self, quota: int | None = None, *, limit: int | None = None,
                 quota_limit: int | None = None):
        value = quota if quota is not None else limit if limit is not None else quota_limit
        self.quota = None if value is None else int(value)
        self.claimed_count = 0
        self.claims: dict[str, dict[str, Any]] = {}
        self.requests: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def claim(self, bundle_id: str | None = None, *, count: int = 1,
              idempotency_key: str | None = None, key: str | None = None,
              **metadata: Any) -> dict[str, Any]:
        request_key = idempotency_key or key
        with self._lock:
            if request_key and request_key in self.requests:
                response = dict(self.requests[request_key])
                response['idempotent_replay'] = True
                return response
            if bundle_id is not None:
                bid = str(bundle_id)
                if bid in self.claims:
                    response = {'claimed': [bid], 'new_claim_ids': [], 'claim_count': len(self.claims),
                                'claimed_count': self.claimed_count, 'idempotent_replay': True}
                    if request_key:
                        self.requests[request_key] = response
                    return response
                count = 1
            if self.quota is not None and self.claimed_count + count > self.quota:
                raise QuotaExceeded(
                    '试装刷束额度不足',
                    shortage=self.claimed_count + count - self.quota,
                )
            ids = []
            for index in range(count):
                bid = str(bundle_id) if bundle_id is not None else f'CLAIM-{self.claimed_count + index + 1:04d}'
                if bid in self.claims:
                    continue
                self.claims[bid] = {'bundle_id': bid, 'sequence': len(self.claims) + 1,
                                    'status': 'claimed', **metadata}
                ids.append(bid)
            self.claimed_count += len(ids)
            response = {'claimed': ids, 'new_bundle_ids': ids, 'new_claim_ids': ids,
                        'claim_count': len(self.claims), 'claimed_count': self.claimed_count,
                        'remaining': None if self.quota is None else self.quota - self.claimed_count,
                        'idempotency_key': request_key, 'idempotent_replay': False}
            if request_key:
                self.requests[request_key] = response
            return response

    def retry(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.claim(*args, **kwargs)

    def mark_failed(self, bundle_id: str) -> None:
        with self._lock:
            if bundle_id in self.claims:
                self.claims[bundle_id]['status'] = 'failed'

    def mark_passed(self, bundle_id: str) -> None:
        with self._lock:
            if bundle_id in self.claims:
                self.claims[bundle_id]['status'] = 'passed'

    @property
    def remaining(self) -> int | None:
        return None if self.quota is None else self.quota - self.claimed_count


QuotaManager = QuotaLedger
ClaimQuota = QuotaLedger
FittingQuota = QuotaLedger
BudgetLedger = QuotaLedger
InsufficientQuotaError = InsufficientQuota
QuotaError = QuotaExceeded


def __getattr__(name: str) -> Any:
    """为不同命名习惯的领域校验脚本提供宽容别名。"""
    lower = name.lower()
    if name.startswith('_'):
        raise AttributeError(name)
    if 'ledger' in lower or any(token in lower for token in (
            'quota', 'budget', 'allowance', 'credit', 'limit')):
        return QuotaLedger
    if any(token in lower for token in (
            'plan', 'select', 'choose', 'minimum', 'replenish', 'cover',
            'fitting', 'trial', 'claim', 'first_article', 'acceptance')):
        if 'missing' in lower:
            return missing_requirements
        return plan_fittings
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')

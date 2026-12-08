"""HTTP layer for 价格规则集的维护、发布校验与版本对比 (S3-SALES-030).

S2-IAM is not available in this ticket, so the principal is read from headers through a
documented stub: X-Role / X-User / X-Org-Id and an optional X-Site-Id data scope. Swapping
the dependency for the real IAM middleware is the only integration change required.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.config import app_timezone
from app.models import PriceRuleSet
from app.price_rules import (
    NotFound,
    create_draft,
    current_published,
    delete_draft,
    diff,
    get_rule_set,
    list_rule_sets,
    publish,
    require_read,
    require_write,
    update_draft,
)
from app.schemas import (
    ErrorBody,
    PriceRuleSetCreate,
    PriceRuleSetDetail,
    PriceRuleSetDiff,
    PriceRuleSetList,
    PriceRuleSetSummary,
    PriceRuleSetUpdate,
    Principal,
)

router = APIRouter(prefix="/api/sales/price-rule-sets", tags=["价格规则集"])

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    403: {"model": ErrorBody, "description": "角色只读"},
    404: {"model": ErrorBody, "description": "不存在或不在数据范围内"},
    409: {"model": ErrorBody, "description": "状态不允许该操作"},
    422: {"model": ErrorBody, "description": "逐条列出错误路径与原因"},
}


def get_session(request: Request) -> Iterator[Session]:
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="数据库尚未就绪")
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]


def get_principal(
    x_role: Annotated[str | None, Header(alias="X-Role")] = None,
    x_user: Annotated[str | None, Header(alias="X-User")] = None,
    x_org_id: Annotated[str | None, Header(alias="X-Org-Id")] = None,
    x_site_id: Annotated[str | None, Header(alias="X-Site-Id")] = None,
) -> Principal:
    """S2-IAM stub. Missing identity → 401, unknown role → 403, else pass through."""
    if not x_role or not x_org_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少身份信息：需要 X-Role 与 X-Org-Id（S2-IAM 桩）",
        )
    principal = Principal(
        org_id=x_org_id,
        user=(x_user or "unknown").strip() or "unknown",
        role=x_role.strip(),
        site_id=(x_site_id or "").strip() or None,
    )
    require_read(principal.role)
    return principal


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def _check_site_scope(principal: Principal, site_id: str) -> None:
    if principal.site_id is not None and principal.site_id != site_id:
        raise NotFound("价格规则集不存在")


def _detail(rule_set: PriceRuleSet) -> PriceRuleSetDetail:
    return PriceRuleSetDetail.model_validate(rule_set)


@router.get(
    "",
    response_model=PriceRuleSetList,
    summary="列表：状态与生效日期",
    responses=ERROR_RESPONSES,
)
def list_endpoint(
    session: SessionDep,
    principal: PrincipalDep,
    site_id: str | None = Query(default=None, max_length=64),
    rule_status: str | None = Query(
        default=None,
        alias="status",
        pattern="^(draft|published|archived)$",
        description="draft / published / archived",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> PriceRuleSetList:
    require_read(principal.role)
    scoped_site = site_id or principal.site_id
    if site_id is not None and principal.site_id is not None and site_id != principal.site_id:
        raise NotFound("数据范围外")
    rows, total = list_rule_sets(
        session,
        org_id=principal.org_id,
        site_id=scoped_site,
        status=rule_status,
        limit=limit,
        offset=offset,
    )
    return PriceRuleSetList(
        items=[PriceRuleSetSummary.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "",
    response_model=PriceRuleSetDetail,
    status_code=status.HTTP_201_CREATED,
    summary="新建草稿（可用 copy_from 复制某版本）",
    responses=ERROR_RESPONSES,
)
def create_endpoint(
    payload: PriceRuleSetCreate, session: SessionDep, principal: PrincipalDep
) -> PriceRuleSetDetail:
    require_write(principal.role)
    _check_site_scope(principal, payload.site_id)
    rule_set = create_draft(
        session,
        org_id=principal.org_id,
        site_id=payload.site_id,
        effective_from=payload.effective_from,
        details=payload.details,
        actor=principal.user,
        copy_from=payload.copy_from,
        note=payload.note,
    )
    return _detail(rule_set)


@router.get(
    "/diff",
    response_model=PriceRuleSetDiff,
    summary="逐项列出两个版本的差异",
    responses=ERROR_RESPONSES,
)
def diff_endpoint(
    session: SessionDep,
    principal: PrincipalDep,
    from_id: uuid.UUID = Query(alias="from"),
    to_id: uuid.UUID = Query(alias="to"),
) -> PriceRuleSetDiff:
    require_read(principal.role)
    for rule_set_id in (from_id, to_id):
        get_rule_set(session, rule_set_id, org_id=principal.org_id, site_id=principal.site_id)
    return PriceRuleSetDiff(**diff(session, from_id, to_id))


@router.get(
    "/current",
    response_model=PriceRuleSetDetail,
    summary="当前生效版本（published）",
    responses=ERROR_RESPONSES,
)
def current_endpoint(
    session: SessionDep,
    principal: PrincipalDep,
    site_id: str | None = Query(default=None, max_length=64),
) -> PriceRuleSetDetail:
    require_read(principal.role)
    target_site = site_id or principal.site_id
    if target_site is None:
        raise HTTPException(status_code=422, detail="需要 site_id 或 X-Site-Id")
    _check_site_scope(principal, target_site)
    return _detail(current_published(session, org_id=principal.org_id, site_id=target_site))


@router.get(
    "/{rule_set_id}",
    response_model=PriceRuleSetDetail,
    summary="详情（含全部明细）",
    responses=ERROR_RESPONSES,
)
def get_endpoint(
    rule_set_id: uuid.UUID, session: SessionDep, principal: PrincipalDep
) -> PriceRuleSetDetail:
    require_read(principal.role)
    return _detail(
        get_rule_set(session, rule_set_id, org_id=principal.org_id, site_id=principal.site_id)
    )


@router.put(
    "/{rule_set_id}",
    response_model=PriceRuleSetDetail,
    summary="整组替换明细（仅 draft，published/archived 返回 409）",
    responses=ERROR_RESPONSES,
)
def put_endpoint(
    rule_set_id: uuid.UUID,
    payload: PriceRuleSetUpdate,
    session: SessionDep,
    principal: PrincipalDep,
) -> PriceRuleSetDetail:
    require_write(principal.role)
    get_rule_set(session, rule_set_id, org_id=principal.org_id, site_id=principal.site_id)
    rule_set = update_draft(session, rule_set_id, payload.details, actor=principal.user)
    if "note" in payload.model_fields_set:
        rule_set.note = payload.note
        session.commit()
    return _detail(rule_set)


@router.post(
    "/{rule_set_id}/publish",
    response_model=PriceRuleSetDetail,
    summary="发布（校验通过后旧 published 置 archived）",
    responses=ERROR_RESPONSES,
)
def publish_endpoint(
    rule_set_id: uuid.UUID, session: SessionDep, principal: PrincipalDep
) -> PriceRuleSetDetail:
    require_write(principal.role)
    rule_set = get_rule_set(
        session, rule_set_id, org_id=principal.org_id, site_id=principal.site_id
    )
    today = dt.datetime.now(app_timezone()).date()
    return _detail(publish(session, rule_set.id, principal.user, today=today))


@router.delete(
    "/{rule_set_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除草稿（仅 draft；已发布版本被历史报价引用，409）",
    responses=ERROR_RESPONSES,
)
def delete_endpoint(
    rule_set_id: uuid.UUID, session: SessionDep, principal: PrincipalDep
) -> Response:
    require_write(principal.role)
    get_rule_set(session, rule_set_id, org_id=principal.org_id, site_id=principal.site_id)
    delete_draft(session, rule_set_id, actor=principal.user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)

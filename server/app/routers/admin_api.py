import secrets
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from server.app import auth, config, db
from server.app.credentials import validate_template

router = APIRouter(prefix="/admin")


def require_admin_session(request: Request) -> str:
    """FastAPI dependency: require a valid admin session cookie.

    Returns the username encoded in the session token. Raises 401 if the
    cookie is missing or the token is invalid/expired.
    """
    token = request.cookies.get(auth.SESSION_COOKIE_NAME)
    username = auth.verify_session_token(token) if token else None
    if username is None:
        raise HTTPException(status_code=401, detail="admin session required")
    return username


@router.post("/api/register-tokens")
def create_register_token(request: Request, _admin: str = Depends(require_admin_session)) -> dict:
    conn = request.app.state.db_conn
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.utcnow() + timedelta(seconds=config.TOKEN_TTL_SECONDS)).isoformat()
    db.create_register_token(conn, token, expires_at)
    install_command = (
        f"curl -fsSL {config.CENTRAL_URL}/install/install.sh | sudo bash -s -- "
        f"--central-url {config.CENTRAL_URL} --token {token}"
    )
    return {"token": token, "expires_at": expires_at, "install_command": install_command}


class CreateRuleRequest(BaseModel):
    listen_port: int = Field(ge=1, le=65535)
    target_host: str = Field(min_length=1)
    target_port: int = Field(ge=1, le=65535)
    username_template: str
    password_template: str

    @field_validator("username_template", "password_template")
    @classmethod
    def _check_template(cls, value: str) -> str:
        # ValueError -> FastAPI 422 with this message.
        validate_template(value)
        return value


class UpdateRuleRequest(BaseModel):
    listen_port: int | None = Field(default=None, ge=1, le=65535)
    target_host: str | None = Field(default=None, min_length=1)
    target_port: int | None = Field(default=None, ge=1, le=65535)
    username_template: str | None = None
    password_template: str | None = None
    enabled: bool | None = None

    @field_validator("username_template", "password_template")
    @classmethod
    def _check_template(cls, value: str | None) -> str | None:
        if value is not None:
            validate_template(value)
        return value


def _reject_duplicate_port(conn, node_id: int, listen_port: int, exclude_rule_id=None) -> None:
    clash = db.enabled_rule_with_port(conn, node_id, listen_port, exclude_rule_id)
    if clash is not None:
        raise HTTPException(
            status_code=422,
            detail=(
                f"listen_port {listen_port} is already used by enabled rule "
                f"{clash['id']} on node {node_id}"
            ),
        )


@router.post("/api/nodes/{node_id}/pause")
def pause_node(
    node_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    if not db.set_node_paused(conn, node_id, True):
        raise HTTPException(status_code=404, detail="node not found")
    request.app.state.cache.refresh()
    return {"ok": True}


@router.post("/api/nodes/{node_id}/resume")
def resume_node(
    node_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    if not db.set_node_paused(conn, node_id, False):
        raise HTTPException(status_code=404, detail="node not found")
    request.app.state.cache.refresh()
    return {"ok": True}


@router.delete("/api/nodes/{node_id}", status_code=204)
def delete_node(
    node_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> None:
    """Delete a node, its rules and stats, and thereby revoke its secret.

    The node's agent gets 401s from then on; the gost services already
    running on that host keep running until it is uninstalled or
    re-provisioned, but they are no longer served by get_proxies.
    """
    conn = request.app.state.db_conn
    if not db.delete_node(conn, node_id):
        raise HTTPException(status_code=404, detail="node not found")
    request.app.state.cache.refresh()


@router.post("/api/nodes/{node_id}/rules", status_code=201)
def create_rule(
    node_id: int,
    body: CreateRuleRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    if db.get_node(conn, node_id) is None:
        raise HTTPException(status_code=404, detail="node not found")
    _reject_duplicate_port(conn, node_id, body.listen_port)
    rule_id = db.create_rule(
        conn,
        node_id,
        body.listen_port,
        body.target_host,
        body.target_port,
        body.username_template,
        body.password_template,
    )
    request.app.state.cache.refresh()
    return db.get_rule(conn, rule_id)


@router.get("/api/nodes/{node_id}/rules")
def list_rules(
    node_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> list[dict]:
    conn = request.app.state.db_conn
    return db.list_rules(conn, node_id=node_id)


@router.patch("/api/rules/{rule_id}")
def update_rule(
    rule_id: int,
    body: UpdateRuleRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    existing = db.get_rule(conn, rule_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="rule not found")

    fields = body.model_dump(exclude_unset=True)
    if "enabled" in fields:
        fields["enabled"] = int(fields["enabled"])

    # Same duplicate-port guard as create, applied to the rule's resulting
    # state (changing its port, or re-enabling it onto a port taken since).
    new_port = fields.get("listen_port", existing["listen_port"])
    new_enabled = fields.get("enabled", existing["enabled"])
    if new_port is not None and new_enabled:
        _reject_duplicate_port(conn, existing["node_id"], new_port, exclude_rule_id=rule_id)
    if fields:
        db.update_rule(conn, rule_id, **fields)
    request.app.state.cache.refresh()
    return db.get_rule(conn, rule_id)


@router.delete("/api/rules/{rule_id}", status_code=204)
def delete_rule(
    rule_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> None:
    conn = request.app.state.db_conn
    db.delete_rule(conn, rule_id)
    request.app.state.cache.refresh()


class BulkRuleIdsRequest(BaseModel):
    rule_ids: list[int] = Field(min_length=1)


class BulkSetEnabledRequest(BulkRuleIdsRequest):
    enabled: bool


@router.post("/api/rules/bulk-delete")
def bulk_delete_rules(
    body: BulkRuleIdsRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    """Delete every rule_id given, skipping any that no longer exist (same
    idempotent-delete semantics as the single-rule DELETE route)."""
    conn = request.app.state.db_conn
    deleted = sum(1 for rule_id in body.rule_ids if db.delete_rule(conn, rule_id))
    request.app.state.cache.refresh()
    return {"deleted": deleted}


@router.post("/api/rules/bulk-set-enabled")
def bulk_set_rules_enabled(
    body: BulkSetEnabledRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    """Enable or disable every rule_id given, skipping any that don't exist.

    Enabling runs the same duplicate-port guard as the single-rule PATCH
    route, per rule -- a rule whose port now collides with another enabled
    rule on the same node is skipped (not enabled) rather than failing the
    whole batch.
    """
    conn = request.app.state.db_conn
    updated = 0
    skipped: list[int] = []
    for rule_id in body.rule_ids:
        existing = db.get_rule(conn, rule_id)
        if existing is None:
            continue
        if body.enabled:
            try:
                _reject_duplicate_port(
                    conn, existing["node_id"], existing["listen_port"], exclude_rule_id=rule_id
                )
            except HTTPException:
                skipped.append(rule_id)
                continue
        db.update_rule(conn, rule_id, enabled=int(body.enabled))
        updated += 1
    request.app.state.cache.refresh()
    return {"updated": updated, "skipped": skipped}


class CreateRuleTemplateRequest(BaseModel):
    name: str = Field(min_length=1)
    # Reuses CreateRuleRequest's own per-item validation (port ranges,
    # non-empty target_host, placeholder-template checks) so a template
    # item can't carry a rule config the single-rule create route would
    # itself reject.
    items: list[CreateRuleRequest] = Field(min_length=1, max_length=10)


class ApplyRuleTemplateRequest(BaseModel):
    node_ids: list[int] = Field(min_length=1)


def _template_dict(template: dict) -> dict:
    """Shape a `db.get_rule_template`/`list_rule_templates` row for the API response."""
    return {
        "id": template["id"],
        "name": template["name"],
        "is_default": bool(template.get("is_default", 0)),
        "created_at": template["created_at"],
        "items": [
            {k: item[k] for k in
             ("listen_port", "target_host", "target_port", "username_template", "password_template")}
            for item in template["items"]
        ],
    }


@router.post("/api/rule-templates", status_code=201)
def create_rule_template(
    body: CreateRuleTemplateRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    template_id = db.create_rule_template(conn, body.name, [item.model_dump() for item in body.items])
    return _template_dict(db.get_rule_template(conn, template_id))


@router.get("/api/rule-templates")
def list_rule_templates(request: Request, _admin: str = Depends(require_admin_session)) -> list[dict]:
    conn = request.app.state.db_conn
    return [_template_dict(t) for t in db.list_rule_templates(conn)]


@router.put("/api/rule-templates/{template_id}")
def update_rule_template(
    template_id: int,
    body: CreateRuleTemplateRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    old_template = db.get_rule_template(conn, template_id)
    if old_template is None:
        raise HTTPException(status_code=404, detail="rule template not found")
    old_items_by_port = {item["listen_port"]: item for item in old_template["items"]}

    db.update_rule_template(conn, template_id, body.name,
                            [item.model_dump() for item in body.items])

    template = db.get_rule_template(conn, template_id)
    new_items_by_port = {item["listen_port"]: item for item in template["items"]}

    old_ports = set(old_items_by_port)
    new_ports = set(new_items_by_port)
    removed_ports = old_ports - new_ports
    added_ports = new_ports - old_ports
    kept_ports = old_ports & new_ports

    # Surgical sync: UPDATE in place (keeps rule_id + confirmed_at),
    # only DELETE removed ports, only CREATE added ports. If the target
    # didn't change at all, confirmed_at is preserved and get_proxies
    # keeps serving the rule without any blip.
    all_nodes = db.list_nodes(conn)
    changed = False
    for node in all_nodes:
        nid = node["id"]
        node_rules = db.list_rules(conn, node_id=nid)
        rules_by_port = {r["listen_port"]: r for r in node_rules}

        for port in removed_ports:
            if port in rules_by_port:
                db.delete_rule(conn, rules_by_port[port]["id"])
                changed = True

        for port in kept_ports:
            if port in rules_by_port:
                new_item = new_items_by_port[port]
                db.update_rule(conn, rules_by_port[port]["id"],
                               target_host=new_item["target_host"],
                               target_port=new_item["target_port"],
                               username_template=new_item["username_template"],
                               password_template=new_item["password_template"],
                               source_template_id=template_id)
                changed = True

        for port in added_ports:
            if db.enabled_rule_with_port(conn, nid, port) is None:
                new_item = new_items_by_port[port]
                db.create_rule(
                    conn, nid, port, new_item["target_host"],
                    new_item["target_port"], new_item["username_template"],
                    new_item["password_template"], source_template_id=template_id,
                )
                changed = True

    if changed:
        request.app.state.cache.refresh()

    return _template_dict(template)


@router.post("/api/rule-templates/{template_id}/set-default")
def set_default_template(
    template_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    if db.get_rule_template(conn, template_id) is None:
        raise HTTPException(status_code=404, detail="rule template not found")
    db.set_default_template(conn, template_id)
    return {"ok": True}


@router.post("/api/rule-templates/{template_id}/unset-default")
def unset_default_template(
    template_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    if db.get_rule_template(conn, template_id) is None:
        raise HTTPException(status_code=404, detail="rule template not found")
    db.set_default_template(conn, None)
    return {"ok": True}


@router.delete("/api/rule-templates/{template_id}", status_code=204)
def delete_rule_template(
    template_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> None:
    conn = request.app.state.db_conn
    if not db.delete_rule_template(conn, template_id):
        raise HTTPException(status_code=404, detail="rule template not found")


@router.post("/api/rule-templates/{template_id}/clone")
def clone_rule_template(
    template_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    template = db.get_rule_template(conn, template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="rule template not found")
    items = [
        {k: item[k] for k in
         ("listen_port", "target_host", "target_port", "username_template", "password_template")}
        for item in template["items"]
    ]
    new_id = db.create_rule_template(conn, f"{template['name']} (副本)", items)
    return _template_dict(db.get_rule_template(conn, new_id))


@router.post("/api/rule-templates/{template_id}/reapply-all")
def reapply_template_to_all_nodes(
    template_id: int,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    """Ensure every node has exactly the template's current rules.

    Uses in-place UPDATE for ports that already exist (preserving rule_id
    and confirmed_at so get_proxies never 503s), only DELETE for ports
    removed from the template, and CREATE for newly added ports. Also
    cleans up legacy untracked rules by matching ports + source_template_id.
    """
    conn = request.app.state.db_conn
    template = db.get_rule_template(conn, template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="rule template not found")

    tpl_items_by_port = {item["listen_port"]: item for item in template["items"]}
    tpl_ports = set(tpl_items_by_port)

    # Collect ports from old tracked rules that may no longer be in the
    # template (removed in a prior edit) — these need cleanup too.
    cursor = conn.cursor()
    cursor.execute(
        "SELECT DISTINCT listen_port FROM rules WHERE source_template_id = ?",
        (template_id,),
    )
    stale_tracked_ports = {row[0] for row in cursor.fetchall()} - tpl_ports

    all_nodes = db.list_nodes(conn)
    updated = 0
    removed = 0
    created = 0
    for node in all_nodes:
        nid = node["id"]
        node_rules = db.list_rules(conn, node_id=nid)
        rules_by_port = {r["listen_port"]: r for r in node_rules}

        # Delete stale tracked rules (ports removed from template)
        for port in stale_tracked_ports:
            if port in rules_by_port:
                db.delete_rule(conn, rules_by_port[port]["id"])
                removed += 1

        # Update or create for each current template item
        for port, item in tpl_items_by_port.items():
            if port in rules_by_port:
                db.update_rule(conn, rules_by_port[port]["id"],
                               target_host=item["target_host"],
                               target_port=item["target_port"],
                               username_template=item["username_template"],
                               password_template=item["password_template"],
                               source_template_id=template_id)
                updated += 1
            else:
                db.create_rule(
                    conn, nid, port, item["target_host"],
                    item["target_port"], item["username_template"],
                    item["password_template"], source_template_id=template_id,
                )
                created += 1

    request.app.state.cache.refresh()
    return {"updated": updated, "removed": removed, "created": created,
            "nodes": len(all_nodes)}


@router.post("/api/rule-templates/{template_id}/apply")
def apply_rule_template(
    template_id: int,
    body: ApplyRuleTemplateRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    """Create one rule per template item on every node_id given.

    A (node, item) pair is skipped -- not a batch-wide failure -- when the
    node doesn't exist, or when the item's listen_port already clashes
    with an existing enabled rule on that node (e.g. re-applying the same
    template to a node it was already applied to).
    """
    conn = request.app.state.db_conn
    template = db.get_rule_template(conn, template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="rule template not found")

    created = 0
    skipped: list[dict] = []
    for node_id in body.node_ids:
        if db.get_node(conn, node_id) is None:
            skipped.append({"node_id": node_id, "reason": "node not found"})
            continue
        for item in template["items"]:
            if db.enabled_rule_with_port(conn, node_id, item["listen_port"]) is not None:
                skipped.append({
                    "node_id": node_id, "listen_port": item["listen_port"],
                    "reason": "port already in use on this node",
                })
                continue
            db.create_rule(
                conn, node_id, item["listen_port"], item["target_host"], item["target_port"],
                item["username_template"], item["password_template"],
                source_template_id=template_id,
            )
            created += 1
    request.app.state.cache.refresh()
    return {"created": created, "skipped": skipped}


class CreateApiKeyRequest(BaseModel):
    name: str = Field(min_length=1)


@router.post("/api/apikeys", status_code=201)
def create_apikey(
    body: CreateApiKeyRequest,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> dict:
    conn = request.app.state.db_conn
    key = secrets.token_urlsafe(24)
    db.create_apikey(conn, key, body.name)
    request.app.state.cache.refresh()
    return {"key": key, "name": body.name}


@router.get("/api/apikeys")
def list_apikeys(
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> list[dict]:
    conn = request.app.state.db_conn
    return db.list_apikeys(conn)


@router.delete("/api/apikeys/{key}", status_code=204)
def revoke_apikey(
    key: str,
    request: Request,
    _admin: str = Depends(require_admin_session),
) -> None:
    conn = request.app.state.db_conn
    db.revoke_apikey(conn, key)
    request.app.state.cache.refresh()

"""部门权限判定：**一张表、一个纯函数**。

## 为什么是一个纯函数

权限判断散在十个地方，就一定会有一处漏写。所以全部收敛到 `decide(sub, action, res)`：
列表、详情、检索、缓存、页面解释都调它，谁都不许自己写 `if role == 'admin'`。

纯函数意味着不碰 DB、不读环境变量，测试里给两个 dict 就能回放，页面上也能原样展示
「这条为什么被拒」——`Decision.reason` 就是给评审看的那一行字。

## 与全量模型的关系

判定表与 `backend/app/services/permission.py::decide()` 同源，切片这里做了三处减法，
都是为了在单组织演示里能跑通，不是偷懒：

- **没有 tenant 层**：单组织部署，租户两步（tenant-mismatch / tenant-admin）省掉；
- **部门两级**：`departments.path` 用物化路径 `/eng/qa`，`dept_admin` 靠前缀判子树；
- **敏感度上限**：`user` 取 2（dept 级）而不是全量模型里的 internal(1)。原因是切片里
  部门文档默认就是 dept(2) 级，若按 1 封顶，用户连自己部门的合同都看不见，演示就假了。
  这条差异写在 docs/architecture/department-permission.md，不藏着。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 敏感度：数值越大越敏感，判定只比数值
SENSITIVITY = {"public": 0, "internal": 1, "dept": 2, "confidential": 3}

# 角色的敏感度上限：能看见 <= 该值的文档
ROLE_CEILING = {"admin": 3, "dept_admin": 2, "user": 2, "viewer": 1}

# 可见范围
VISIBILITIES = ("company", "dept", "private")

# 可写角色（viewer 只读）
WRITE_ROLES = {"admin", "dept_admin", "user"}

WRITE_ACTIONS = {"create", "update", "delete", "upload", "manage", "grant"}

# 中文标签：页面直接显示，不让前端各写一套
REASON_LABEL = {
    "explicit-deny": "显式拒绝",
    "admin": "管理员",
    "read-only-role": "只读角色",
    "sensitivity-grant": "敏感度放宽（显式授权）",
    "sensitivity-exceeded": "超出角色敏感度上限",
    "department-subtree": "本部门子树",
    "explicit-allow": "显式授权",
    "company-visible": "全公司可见",
    "same-department": "同部门",
    "owner": "文档所有者",
    "department-mismatch": "跨部门不可见",
}


@dataclass(frozen=True)
class Subject:
    user_id: str
    role: str
    dept_code: str | None = None
    dept_path: str = ""          # 物化路径 /eng/qa
    grants: tuple = ()           # ({subject_type, subject_id, resource_id, action, effect}, ...)


@dataclass(frozen=True)
class Resource:
    doc_id: str
    owner_id: str | None = None
    dept_code: str | None = None
    visibility: str = "dept"
    sensitivity: int = 1


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    grant_id: str | None = None
    detail: str = ""

    def as_dict(self) -> dict:
        return {"allowed": self.allowed, "reason": self.reason,
                "label": REASON_LABEL.get(self.reason, self.reason),
                "grant_id": self.grant_id, "detail": self.detail}


def _grant_applies(g: dict, sub: Subject, res: Resource, action: str) -> bool:
    """一条授权对本次判定是否生效。subject_type 支持 user / department / role。"""
    if g.get("action") not in (action, "*"):
        return False
    if g.get("resource_id") and g["resource_id"] != res.doc_id:
        return False
    st, sid = g.get("subject_type"), g.get("subject_id")
    if st == "user":
        return sid == sub.user_id
    if st == "department":
        return bool(sub.dept_code) and sid == sub.dept_code
    if st == "role":
        return sid == sub.role
    return False


def decide_trace(sub: Subject, action: str, res: Resource,
                 dept_aliases: tuple[str, ...] = ()) -> tuple[Decision, list[dict]]:
    """判定 + 逐条轨迹。**判定逻辑只有这一份**，`decide()` 是它丢掉轨迹的薄壳。

    轨迹给两处用：页面上画「为什么允许 / 为什么拒绝」，以及出问题时对账
    "我以为是部门拦的，其实是敏感度拦的"。轨迹只记规则名与结论，不记正文。
    """
    visible_depts = {sub.dept_code, *dept_aliases} - {None}
    steps: list[dict] = []

    def step(rule: str, status: str, note: str = "") -> None:
        steps.append({"rule": rule, "label": REASON_LABEL.get(rule, rule),
                      "status": status, "note": note})

    # 1. 显式 deny 永远优先——允许之后再加拒绝，是运维的唯一补救手段
    for g in sub.grants:
        if g.get("effect") == "deny" and _grant_applies(g, sub, res, action):
            step("explicit-deny", "hit", g.get("reason") or "命中显式拒绝")
            return Decision(False, "explicit-deny", str(g.get("id")),
                            g.get("reason") or "命中显式拒绝"), steps
    step("explicit-deny", "pass", "无显式拒绝")

    # 2. 管理员：不管部门与敏感度
    if sub.role == "admin":
        step("admin", "hit", "管理员可见全部文档")
        return Decision(True, "admin", detail="管理员可见全部文档"), steps
    step("admin", "pass", f"角色 {sub.role} 非管理员")

    # 3. 写操作：viewer 一律拒绝
    if action in WRITE_ACTIONS and sub.role not in WRITE_ROLES:
        step("read-only-role", "hit", "viewer 只读")
        return Decision(False, "read-only-role", detail="viewer 只读"), steps
    step("read-only-role", "pass", f"动作 {action} / 角色 {sub.role}")

    # 4. 敏感度上限：超限时只有显式 allow 能救
    level = int(res.sensitivity if res.sensitivity is not None else 1)
    ceiling = ROLE_CEILING.get(sub.role, 0)
    if level > ceiling:
        for g in sub.grants:
            if g.get("effect") == "allow" and _grant_applies(g, sub, res, action):
                step("sensitivity-grant", "hit", f"敏感度 {level} > 上限 {ceiling}，靠授权放行")
                return Decision(True, "sensitivity-grant", str(g.get("id")),
                                f"敏感度 {level} > 上限 {ceiling}，靠授权放行"), steps
        step("sensitivity-exceeded", "hit", f"敏感度 {level} 超过 {sub.role} 的上限 {ceiling}")
        return Decision(False, "sensitivity-exceeded",
                        detail=f"敏感度 {level} 超过 {sub.role} 的上限 {ceiling}"), steps
    step("sensitivity-exceeded", "pass", f"敏感度 {level} ≤ 上限 {ceiling}")

    # 5. dept_admin 管本部门子树
    if sub.role == "dept_admin" and sub.dept_path and res.dept_code:
        if res.dept_code in visible_depts or res.dept_code == sub.dept_code:
            step("department-subtree", "hit", f"{res.dept_code} 在 {sub.dept_path} 子树内")
            return Decision(True, "department-subtree",
                            detail=f"{res.dept_code} 在 {sub.dept_path} 子树内"), steps
    step("department-subtree", "pass",
         "非 dept_admin 或不在子树" if sub.role == "dept_admin" else "仅 dept_admin 适用")

    # 6. 显式 allow
    for g in sub.grants:
        if g.get("effect") == "allow" and _grant_applies(g, sub, res, action):
            note = g.get("reason") or "命中显式授权"
            step("explicit-allow", "hit", note)
            return Decision(True, "explicit-allow", str(g.get("id")), note), steps
    step("explicit-allow", "pass", "无命中授权")

    # 7. 可见范围
    if res.visibility == "company":
        step("company-visible", "hit", "全公司可见")
        return Decision(True, "company-visible", detail="全公司可见"), steps
    step("company-visible", "pass", f"可见范围是 {res.visibility}")
    if res.visibility == "dept" and res.dept_code and res.dept_code in visible_depts:
        step("same-department", "hit", f"同部门 {res.dept_code}")
        return Decision(True, "same-department", detail=f"同部门 {res.dept_code}"), steps
    step("same-department", "pass",
         f"文档部门 {res.dept_code or '未分配'} / 可见部门 {sorted(visible_depts) or '无'}")
    if res.visibility == "private" and res.owner_id and res.owner_id == sub.user_id:
        step("owner", "hit", "本人上传")
        return Decision(True, "owner", detail="本人上传"), steps
    step("owner", "pass", "非本人上传")

    detail = (f"文档属 {res.dept_code or '未分配'}，可见范围 {res.visibility}，"
              f"不在 {sub.dept_code or '未分配'} 的范围内")
    step("department-mismatch", "hit", detail)
    return Decision(False, "department-mismatch", detail=detail), steps


def decide(sub: Subject, action: str, res: Resource, dept_aliases: tuple[str, ...] = ()) -> Decision:
    """判定顺序与全量模型一致，逐条都能说出理由。

    `dept_aliases` 是 dept_admin 的子树部门码；普通用户传空。
    """
    return decide_trace(sub, action, res, dept_aliases)[0]


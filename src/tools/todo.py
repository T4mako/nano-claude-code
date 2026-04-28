from dataclasses import dataclass, field

# 计划提醒间隔
PLAN_REMINDER_INTERVAL = 3


@dataclass
class PlanItem:
    content: str
    status: str = "pending" # 默认状态为待办
    active_form: str = "" # 待办事项


@dataclass
class PlanningState:
    items: list = field(default_factory=list) # 当前的计划列表
    rounds_since_update: int = 0 # 距离上次更新计划已经过了多少轮对话


class TodoManager:
    def __init__(self):
        self.state = PlanningState()

    # 将模型传入的 items 转换成 PlanItem 数组并渲染
    def update(self, items: list) -> str: 
        if len(items) > 12:
            raise ValueError("Keep the session plan short (max 12 items)")

        normalized = [] # 放经过清洗和验证后的 PlanItem 对象
        in_progress_count = 0
        for index, raw_item in enumerate(items):
            content = str(raw_item.get("content", "")).strip()
            status = str(raw_item.get("status", "pending")).lower()
            active_form = str(raw_item.get("activeForm", "")).strip()
            if not content:
                raise ValueError(f"Item {index}: content required")
            if status not in {"pending", "in_progress", "completed"}: # 检查状态
                raise ValueError(f"Item {index}: invalid status '{status}'")
            if status == "in_progress":
                in_progress_count += 1
            normalized.append(PlanItem(
                content=content,
                status=status,
                active_form=active_form,
            ))
        if in_progress_count > 1:
            raise ValueError("Only one plan item can be in_progress")

        self.state.items = normalized
        self.state.rounds_since_update = 0
        return self.render()

    def note_round_without_update(self) -> None:
        self.state.rounds_since_update += 1

    def reminder(self) -> str | None:
        if not self.state.items:
            return None
        if self.state.rounds_since_update < PLAN_REMINDER_INTERVAL:
            return None
        return "<reminder>Refresh your current plan before continuing.</reminder>"

    # 将待办清单渲染为自然语言，如：
    # [x] 阅读需求文档 
    # [>] 实现登录功能 (Writing login handler)
    # [ ] 编写测试用例
    # [ ] 部署到测试环境

    def render(self) -> str:
        if not self.state.items:
            return "No session plan yet."
        lines = []
        for item in self.state.items:
            marker = {
                "pending": "[ ]",
                "in_progress": "[>]",
                "completed": "[x]",
            }[item.status]
            line = f"{marker} {item.content}"
            if item.status == "in_progress" and item.active_form:
                line += f" ({item.active_form})"
            lines.append(line)
        completed = sum(1 for item in self.state.items if item.status == "completed")
        lines.append(f"\n({completed}/{len(self.state.items)} completed)")
        return "\n".join(lines)


# 全局单例，供其他模块使用
TODO = TodoManager()

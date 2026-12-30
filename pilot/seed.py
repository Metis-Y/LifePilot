"""Reproducible, single-user sample data. Dates relative to initial startup."""
from datetime import date, timedelta

COURSES = ["机器学习", "分布式系统", "自然语言处理", "数据挖掘", "计算机视觉", "软件工程", "学术写作"]
MEETINGS = ["产品设计周会", "项目评审", "实习工作同步", "迭代复盘", "原型评审", "团队周会"]
PERSONAL = ["羽毛球训练", "和朋友吃饭", "游泳训练", "公园慢跑", "吉他课", "读书会"]
NOTES = [
    "请提前看一下共享文档，把问题标在评论区。",
    "大家带上本周进度，会上统一确认下一步。",
    "材料已经发到群文件，有修改直接留言。",
    "今天先过一遍重点，会议结束后再整理纪要。",
    "线上链接在日历里，远程的同学也可以参加。",
    "这次由实习生轮流记录，下次再交换分工。",
    "如果时间有冲突，可以提前在群里协调。",
]
PREFERENCES = [
    "优先保证专业课出勤，遇到会议冲突时先调整会议。",
    "周三晚上尽量保留羽毛球训练。",
    "上午适合深度学习，下午适合团队沟通。",
    "会议之间尽量留十五分钟。",
    "工作日晚上九点后不接工作电话。",
    "早上八点前不安排会议。",
    "跨校区上课需要预留四十分钟。",
    "和朋友的聚餐改期前需要确认。",
    "午饭后习惯休息半小时。",
    "周末希望安排半天阅读。",
    "游泳训练优先安排在晚上。",
    "课程结束后留十分钟整理笔记。",
    "工作汇报尽量控制在半小时以内。",
    "通勤时不参加视频会议。",
    "需要在课程开始前十分钟到教室。",
    "评审前希望留出二十分钟准备材料。",
    "学习计划尽量按九十分钟分段。",
    "不希望临时取消已约好的运动。",
    "周五尽量早点结束工作。",
    "每周日整理下一周的计划。",
]


def meeting_notices(first: date, published: date):
    """Structured cards in the simulated inbox, including ambiguous announcements."""
    offset = (published - first).days
    if not 0 <= offset < 29:
        return []
    count = 2 if offset % 4 == 1 and offset < 28 else 1
    return [dict(id=f"notice-{published}-{i}", title=("实验室组会", "课题组组会")[i],
                 date=(published + timedelta(days=i + 1)).isoformat(), start="14:30", end="15:15")
            for i in range(count)]


def fixtures(first: date):
    events, notices = [], []
    memories = [(f"pref-{i}", "semantic", text) for i, text in enumerate(PREFERENCES)]
    for i in range(30):
        day = (first + timedelta(days=i)).isoformat()
        meeting = MEETINGS[i % 6]
        lesson = COURSES[i % 7]
        leisure = PERSONAL[i % 6]
        for key, domain, title, start, end, place, editable in [
            ("am", "study", lesson, "09:00", "10:35", "教学楼 A302", 0),
            ("pm", "study", COURSES[(i + 1) % 7], "14:00", "15:40", "实验楼 B201", 0),
            ("work", "work", meeting, "15:00" if i % 3 else "11:00",
             "15:45" if i % 3 else "11:45", "飞书会议", 1),
            ("life", "life", leisure, "19:00", "20:30", "校内" if i % 2 == 0 else "校外", 0),
        ]:
            events.append((f"{key}-{day}", day, domain, title, start, end, place, editable))
        for j in range(7 if i < 20 else 6):
            notices.append((len(notices) + 1, day, f"{meeting} · {NOTES[(i+j) % 7]}"))
        past = first - timedelta(days=i + 1)
        memories.append((f"past-{i}", "episodic",
                         f"{past}，{meeting}与{lesson}冲突，改到课后开会，保留了{leisure}。"))
    return events, notices, memories

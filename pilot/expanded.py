"""Extra scenarios for a separate, isolated evaluation store. No application seeding."""
from datetime import timedelta

from .evaluate import BASE, Case
from .student_cases import StudentCase


def day(offset):
    return (BASE + timedelta(days=offset)).isoformat()


# Last month's history is already present in the original dataset.
HABITS = [
    ("小组汇报前我需要独自准备半小时。", "汇报之前先留了半小时梳理讲稿"),
    ("课后改在线会议要留十分钟找安静的地方。", "把线上会放到下课十分钟后，在自习室接入"),
    ("临近考试时我会把晚饭前的一小时留给复习。", "晚饭前留了一小时复习错题"),
    ("项目演示日尽量不要挪动已经约好的晚间活动。", "把演示协调到下午，保留晚上的约定"),
    ("当天有实验时，中午留二十分钟核对设备。", "午餐之后花了二十分钟核对设备"),
    ("开完实习会议后我习惯立即整理十五分钟纪要。", "实习会结束后用十五分钟整理纪要"),
    ("社团活动之前先确认返校的末班车。", "聚会之前查好末班车，提前离场"),
    ("长跑训练后我会安排半小时拉伸和休息。", "跑完步先拉伸休息了半小时"),
]
OTHER_PREFERENCES = (
    "导师发来的实验要求当天整理成清单。", "期中考试当天提早二十分钟进考场。",
    "预约讨论室优先图书馆南区。", "作业提交前留一晚交叉检查。",
    "竞赛报名需要全队核对姓名和学号。", "季度复盘只约工作日下午。",
    "长时间写代码每四十五分钟起身走走。", "午饭通常去第三食堂。",
    "实习排班改变时先问带教同事。", "周六上午适合和队友练习算法题。",
    "晚上十点以后不发送非紧急群消息。", "提前一天确认聚餐人数和忌口。",
)
EPISODES = (
    "周计划排得太满，{action}，当天没有再推迟事项。",
    "临时接到调课通知，和同学重新分配时间，{action}。",
    "第一次尝试把日程分成固定和可调两类，{action}。",
    "实习和学校两边都很忙，{action}，取消了一次非必要讨论。",
    "原定的自习室临时关闭，重新协调后{action}。",
    "和队友复盘了上次迟到的原因，这次{action}。",
    "收到实验室临时通知后先确认了可用时间，{action}。",
    "上午的工作比预期提前结束，下午重新排了计划，{action}。",
    "当天需要在两个校区间往返，预留了通勤时间，{action}。",
    "避免像上次一样连续赶场，{action}，次日再处理剩余邮件。",
)


def history():
    prefs = [p for p, _ in HABITS] + list(OTHER_PREFERENCES)
    for i, text in enumerate(prefs):
        yield f"additional-pref-{i}", "semantic", text
    for i, pattern in enumerate(EPISODES):
        for j, (_, action) in enumerate(HABITS):
            offset = 31 + i * len(HABITS) + j
            yield f"experience-{offset}", "episodic", day(-offset) + "，" + pattern.format(action=action)


# ID, title, due day, time, effort, dependency, already tracked.
TASKS = [
    ("ST-510", "整理传感器标定数据", 3, "19:40", 55, None, True),
    ("ST-511", "上传机器人赛路演材料", 6, "17:20", 70, None, True),
    ("WK-510", "整理远程考勤字段清单", 2, "16:30", 35, None, True),
    ("WK-511", "核对移动端适配清单", 8, "12:10", 45, None, True),
    ("ST-512", "提交标定误差分析", 5, "20:40", 80, "ST-510", True),
    ("WK-512", "同步考勤接口样例", 4, "15:20", 30, "WK-510", True),
    ("LF-510", "续借图书馆书籍", 4, "18:30", 15, None, True),
    ("LF-511", "预订攀岩馆体验课", 9, "19:15", 10, None, True),
    ("ST-513", "预约开源社招新面试", 2, "13:15", 15, None, False),
    ("WK-513", "提交见习排班意向", 5, "17:30", 20, None, False),
    ("LF-513", "归还羽毛球拍", 3, "19:30", 15, None, True),
    ("LF-514", "确认宿舍搬迁时间", 7, "12:30", 10, None, True),
]
MAIL = [
    ("ST-510", "测控实验室", "本周标定安排", "08:15", "两组原始数据都要保留。"),
    ("ST-511", "校机器人队", "路演资料征集", "10:05", "请使用组委会模板。"),
    ("WK-510", "考勤项目组", "远程考勤评审准备", "11:30", "请标明哪些字段可以为空。"),
    ("WK-511", "移动端测试组", "机型适配验收", "14:05", "分别检查平板和手机的布局。"),
]
EVENTS = [
    (2, "study", "嵌入式设备实操", "10:50", "11:40", "工训楼 201"),
    (8, "study", "开源社技术分享", "16:00", "17:15", "报告厅"),
    (4, "life", "志愿服务签到", "11:00", "11:25", "校史馆"),
    (10, "life", "攀岩体验课", "16:20", "17:20", "攀岩馆"),
    (6, "study", "机器人赛路演", "11:20", "12:00", "科创楼"),
    (16, "life", "社团合影", "16:10", "16:40", "南门草坪"),
    (12, "study", "嵌入式系统随堂测验", "10:45", "11:35", "工训楼 202"),
    (23, "life", "室友生日聚餐", "17:20", "18:35", "三食堂"),
]


def install(store):
    """Called only on fresh per-case SQLite stores and their shared embedding source."""
    roles = {"ST": "study", "WK": "work", "LF": "life"}
    sources = {"ST": "课程平台", "WK": "实习看板", "LF": "个人清单"}
    with store.tx() as q:
        q("INSERT INTO memories VALUES (?,?,?,NULL)", list(history()), many=True)
        for key, title, due, clock, minutes, parent, tracked in TASKS:
            prefix = key[:2]
            q("""INSERT INTO assignments(id,domain,title,source,due_at,priority,minutes,depends_on,status,tracked)
                 VALUES(?,?,?,?,?,?,?,?,?,?)""",
              (key, roles[prefix], title, sources[prefix], f"{day(due)} {clock}",
               "高" if parent else "中", minutes, parent, "open", int(tracked)))
        for key, sender, subject, clock, body in MAIL:
            domain = roles[key[:2]]
            channel = "校内邮件" if domain == "study" else "工作邮件"
            q("INSERT INTO inbox VALUES(?,?,?,?,?,?,?,?)", (
                "mail-" + key, domain, channel, sender, subject,
                f"{body}关联任务 {key}，请查看任务详情确认提交时限。", f"{day(0)} {clock}", key))
        for offset, domain, title, start, end, place in EVENTS:
            q("INSERT INTO events VALUES(?,?,?,?,?,?,?,0,0)",
              (f"additional-{offset}", day(offset), domain, title, start, end, place))


def expanded_cases():
    for i, (target, context) in enumerate([
        (3, "小组汇报准备"), (8, "课后参加线上会"), (12, "考前复习"),
        (17, "项目演示和晚间约定"), (21, "实验设备核对"), (25, "实习会后的纪要"),
    ]):
        examples = tuple(f"experience-{31 + j * len(HABITS) + i}" for j in range(len(EPISODES)))
        yield Case("memory", day(target),
                   f"帮我协调 {day(target)} 的安排，给{context}留出合适的时间。"
                   "如果有冲突，给我一个待确认的会议改期方案，其他日程保留。",
                   "study work life", target=(f"additional-pref-{i}", examples), requires_card=True)

    for first, second, a, b in [(2, 8, "study", "study"), (4, 10, "life", "life"),
                                (6, 16, "study", "life"), (12, 23, "study", "life")]:
        labels = {"study": "学习日程", "life": "个人活动"}
        yield Case("multi_day" if a == b else "mixed", day(second),
                   f"请分天列出 {day(first)} 的{labels[a]}和 {day(second)} 的{labels[b]}，"
                   "逐项写日期、名称、开始时间。", "", reads=((a, day(first)), (b, day(second))))
    for offset, role, label in [(6, "study", "课表"), (14, "work", "实习会议")]:
        yield Case("dependent", day(offset + 1),
                   f"查 {day(offset)} 发布的组会邀请，按组会实际举行日对照当天的{label}。"
                   "列出每项日期、名称和时间，判断是否重叠。", "",
                   reads=(("notice", day(offset)), (role, day(offset + 1))), overlap=role == "study")

    for key, sender, _, _, _ in MAIL:
        source = "校内邮件" if key.startswith("ST") else "工作邮件"
        yield StudentCase("message_task", day(0),
                          f"今天{sender}的{source}主题是什么？关联的任务叫什么，哪天几点截止？",
                          "", ids=(key,))
    titles = {row[0]: row[1] for row in TASKS}
    for key in ("ST-512", "WK-512"):
        topic = "实验课的" if key == "ST-512" else "实习项目的"
        yield StudentCase("detail", day(0), f"{topic}「{titles[key]}」之前需要先完成什么？这项任务预计要几分钟？",
                          "", ids=(key,))
    for a, b in (("LF-510", "ST-511"), ("WK-511", "LF-511")):
        yield StudentCase("detail", day(0),
                          f"「{titles[a]}」和「{titles[b]}」分别哪天几点截止？按任务名称分两行列出。", "", ids=(a, b))
    for key in ("ST-513", "WK-513"):
        topic = "课程平台上的" if key == "ST-513" else "实习看板上的"
        yield StudentCase("approval", day(0), f"把{topic}「{titles[key]}」加入待办，保留原来的标题和期限，等我确认。",
                          "", ids=(key,), action="add")
    for key in ("LF-513", "LF-514"):
        yield StudentCase("approval", day(0), f"帮我把生活待办「{titles[key]}」标记为完成，先给我确认。", "",
                          ids=(key,), action="complete")

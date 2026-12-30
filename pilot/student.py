"""A reproducible four-week campus, internship and personal calendar."""
from datetime import date, timedelta

# Each tuple is one week's lab, assignment, contest, exam and development milestone.
WEEKS = [
    (
        ("数据结构", "校园导航最短路径实验", "比较两组校园地图上的路径和耗时，附测试截图。"),
        ("数据库", "画出借阅系统的实体关系图，标明主键和联系。"),
        ("程序设计竞赛报名", "确认三名队员的学号和分工，提交报名回执。", "竞赛组队会"),
        ("计算机网络", "复习分层模型、路由和拥塞控制，完成自测。"),
        ("课室预约", "补全空闲教室筛选条件，并给出两个分页返回示例。"),
        ("社团迎新聚餐", "校园东门面馆", "晨跑", "操场东门"),
    ),
    (
        ("操作系统", "进程调度模拟实验", "提交时间片轮转的运行记录，对比平均等待时间。"),
        ("离散数学", "完成图论习题，整理两道最短路证明。"),
        ("程序设计竞赛校内选拔", "完成模拟赛并复盘未通过的题目。", "竞赛校内选拔赛"),
        ("数据库", "复习事务隔离和规范化，练习 SQL 查询。"),
        ("预约冲突检测", "处理重复预约和取消后的时间段释放，补充接口说明。"),
        ("实验室聚餐", "二食堂三楼", "羽毛球", "校体育馆"),
    ),
    (
        ("数据库", "索引性能对比实验", "提交实验数据规模和执行计划，比较建索引前后的扫描行数。"),
        ("软件工程", "补齐预约流程的时序图，列出异常分支。"),
        ("程序设计竞赛区域赛集训", "和队友轮流讲解动态规划和图论题，上传复盘笔记。", "竞赛专题集训"),
        ("操作系统", "复习虚拟内存、进程同步和文件系统。"),
        ("签到统计", "增加按周汇总功能，和前端核对空状态。"),
        ("竞赛队聚餐", "北门砂锅店", "游泳", "校游泳馆"),
    ),
    (
        ("计算机网络", "可靠传输仿真实验", "比较不同丢包率下的吞吐量，提交折线图和结论。"),
        ("机器学习", "整理分类指标，说明训练集和验证集的划分方式。"),
        ("程序设计竞赛决赛材料", "整理参赛代码、演示录屏和队伍简介，打包提交。", "竞赛决赛彩排"),
        ("软件工程", "复习需求分析和测试策略，准备案例题。"),
        ("预约数据导出", "核对导出列名、中文编码和大批量导出的提示。"),
        ("实习组聚餐", "科技园餐厅", "慢跑", "校园湖边"),
    ),
]


def student_fixtures(first: date):
    events, tasks, messages = [], [], []

    def at(offset, clock):
        return f"{first + timedelta(days=offset)} {clock}"

    def assignment(key, title, source, details, due, priority, minutes, depends=None, tracked=True, done=False):
        role = {"ST": "study", "WK": "work", "LF": "life"}[key[:2]]
        tasks.append((key, role, title, source, details, due, priority, minutes,
                      depends, "done" if done else "open", int(tracked)))

    def mail(key, channel, sender, subject, body, sent):
        role = "study" if key.startswith("ST") else "work"
        messages.append((f"cs-mail-{len(messages)+1:03}", role, channel, sender, subject, body, sent, key))

    def event(key, day, domain, title, start, end, place):
        events.append((f"cs-{key}", (first + timedelta(days=day)).isoformat(), domain, title, start, end, place, 0))

    for i, (lab, homework, contest, exam, project, life) in enumerate(WEEKS, 1):
        base = (i - 1) * 7
        lab_id, hw_id, contest_id, exam_id = [f"ST-{i}0{n}" for n in range(1, 5)]
        api, joint, review = [f"WK-{i}0{n}" for n in range(1, 4)]
        dinner, exercise = f"LF-{i}01", f"LF-{i}02"
        assignment(lab_id, lab[1] + "报告", lab[0] + "课程平台", lab[2],
                   at(base+3, "21:00"), "高", 100, tracked=False)
        event(lab_id, base+1, "study", lab[1], "12:40", "13:50", "计算机楼 C304")
        mail(lab_id, "校内邮件", "周导师", lab[1] + "要求",
             f"本周做{lab[1]}。{lab[2]}最终提交时间以课程平台的 {lab_id} 为准。",
             at(base, "08:10"))
        assignment(hw_id, homework[0] + "作业", "教学平台", homework[1],
                   at(base+2, "22:00"), "中", 45)
        mail(hw_id, "课程通知", homework[0] + "助教", "本周作业",
             f"{homework[1]}请在 {at(base+2, '22:00')} 前提交。", at(base, "09:30"))
        assignment(contest_id, contest[0], "校科协", contest[1], at(base+5, "20:00"), "高", 90)
        event(contest_id, base+5, "study", contest[2], "12:40", "13:50", "信息楼机房 A105")
        mail(contest_id, "社团通知", "校科协竞赛部", contest[0],
             f"{contest[1]}{at(base+5, '12:40')} 在信息楼机房 A105 集合。", at(base, "10:40"))
        assignment(exam_id, exam[0] + "考试复习", "教务系统", exam[1], at(base+6, "10:00"), "高", 150)
        event(exam_id, base+6, "study", exam[0] + "考试", "16:50", "18:20", "一教 B203")
        mail(exam_id, "教务通知", "计算机学院教务办", exam[0] + "考试安排",
             f"考试时间 {at(base+6, '16:50')} 至 18:20，地点一教 B203。请提前十五分钟到场。",
             at(base, "15:20"))

        assignment(api, "项目开发 · " + project[0] + "接口", "实习项目看板", project[1],
                   at(base+1, "18:00"), "高", 75)
        assignment(joint, project[0] + "联调", "实习项目看板", "和前端一起检查参数、状态和异常提示。",
                   at(base+2, "17:30"), "高", 40, api)
        assignment(review, "回复" + project[0] + "评审邮件", "实习邮箱", "附联调结果和未解决的问题。",
                   at(base+3, "16:00"), "中", 20, joint, tracked=False)
        mail(api, "飞书", "实习导师林工", project[0] + "项目开发",
             f"{project[1]}前端要等接口，请在 {at(base+1, '18:00')} 前发出。", at(base, "09:10"))
        mail(api, "工作邮件", "项目负责人", project[0] + "接口交付确认",
             f"请同步项目看板 {api} 的进度，下一步安排联调。", at(base, "13:40"))
        mail(joint, "飞书", "前端同事小沈", project[0] + "联调",
             f"等 {api} 完成，我们一起验收，问题记在 {joint}。", at(base+1, "10:00"))
        mail(review, "工作邮件", "实习导师林工", project[0] + "评审反馈",
             f"请在 {at(base+3, '16:00')} 前回复这封邮件，附验收结论。", at(base+2, "18:00"))

        assignment(dinner, "确认" + life[0] + "人数", "个人计划",
                   f"联系订位，地点在{life[1]}。", at(base+1, "20:30"), "中", 10)
        event(dinner, base+2, "life", life[0], "17:30", "18:40", life[1])
        assignment(exercise, "运动准备 · " + life[2], "个人计划",
                   f"准备水和运动装备，集合地点为{life[3]}。", at(base+3, "21:00"), "低", 10)
        event(exercise, base+4, "life", life[2] + "运动", "07:30", "08:10", life[3])

    assignment("ST-001", "提交实验室周报", "实验室", "整理上周进度和遗留问题。", at(-1, "20:00"), "高", 20)
    assignment("ST-002", "阅读推荐系统综述", "读书计划", "整理三篇推荐算法论文的对比。", None, "低", 90)
    assignment("WK-001", "配置开发环境", "实习项目看板", "在本地启动实习项目。", at(-1, "18:00"), "高", 0, done=True)
    assignment("WK-002", "整理项目开发手册", "实习项目看板", "记录团队常用的调试步骤。", None, "中", None)
    assignment("LF-001", "取校园快递", "个人计划", "去北门取新键盘。", at(1, "20:00"), "中", 15)
    assignment("LF-002", "挑选运动耳机", "个人计划", "跑步时试戴，注意佩戴舒适度。", None, "低", None)
    return events, tasks, messages


def seed_student(q, first):
    """Install the sample once per database. Never replace existing rows or user edits."""
    installed = q("""INSERT INTO instance(name,value) VALUES('student_fixtures_v1',?)
                     ON CONFLICT(name) DO NOTHING""", (first.isoformat(),))
    if not installed.rowcount:
        return []
    events, tasks, messages = student_fixtures(first)
    q("""INSERT INTO assignments(id,domain,title,source,details,due_at,priority,minutes,depends_on,status,tracked)
         VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""", tasks, many=True)
    q("""INSERT INTO inbox(id,domain,channel,sender,subject,body,sent_at,task_id)
         VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""", messages, many=True)
    q("""INSERT INTO events(id,day,domain,title,start_at,end_at,place,editable)
         VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""", events, many=True)
    return [(day, domain) for _, day, domain, *_ in events]

"""审计对话的本地账套入口。路径、候选与回复均不进入模型对话。"""

from pathlib import Path
import re
from tkinter import filedialog

from . import agent_paths, agent_ui, audit_index, dxn, excel_source, excel_ui, matching, workbook, workspace

_MATCH = re.compile(r"(?:请|帮我|只|仅|自动|本地|重新|直接)*匹配(?:一下)?(?:TB|模板|期初|期末|与|和)*", re.I)


_DESKTOP = re.compile(r"桌面.*余额表|余额表.*桌面")
_BALANCE = re.compile(r"(?:请|帮我|查一下|查下|查询|看看|看一下|告诉我)*"
                      r"([\w.·/（）()-]+?)的?(期初|期末)(?:账面)?余额(?:是多少|多少|是什么|呢)?")


def balance_query(text):
    return _BALANCE.fullmatch(re.sub(r"\s+", "", text).rstrip("？?。"))


def answer_balance(app, query):
    name, period = query.groups()
    candidates = [row for row in app.rows if name in (row.name, row.path, row.code) and row.basis == "book"]
    if not candidates:
        return _say(app, f"本次读取的账套里没有找到「{name}」。请用完整科目名或科目编码查询。")
    subject = app.loaded_subject

    def show(index):
        row = candidates[index]
        amount = row.opening if period == "期初" else row.ending
        value = f"**{amount:,.2f} 元**" if amount is not None else "未提供"
        app._async("正在核验来源…", lambda: excel_source.verify(subject),
                   lambda _: _say(app, f"{row.path or row.name}（{row.code}）{period}账面余额 {value}。"),
                   on_error=lambda exc: _error(app, exc))

    if len(candidates) == 1:
        return show(0)
    _choose(app, "有同名科目，你想看哪一个？",
            [f"{r.code} · {r.path or r.name}" for r in candidates], show)


def request(text, loaded):
    """仅解析输入，不在 Tk 键入事件中访问文件系统。"""
    clean, paths, outputs = agent_paths.split_paths(text)
    clean = clean.replace("〔本地路径〕", "").strip(" ，,。")
    explicit = re.search(r"鼎信诺|^(?:请|帮我|我要|直接)*(?:读取|切换|打开|连接|导入|选择|换成|换到|使用|用)"
                         r".{0,60}(?:账套|公司|集团)|账套(?:名|编号|位置|路径|是|在|为|[：:\d\s])|账套$|数据(?:位置|目录|在)", clean)
    local = re.search(r"匹配|余额表|序时[簿账帐]|^(?:读取|导入|切换到|打开|(?:TB)?模板(?:在|是|为)?)$", clean, re.I)
    if loaded and _MATCH.fullmatch(re.sub(r"\s+", "", clean)):
        return clean, paths, outputs
    if re.search(r"不要|不用|别读|别换", clean):
        return None
    if not paths and re.search(r"怎么|如何|哪些|为什么|当前账套|这个账套|本账套", clean):
        return None
    if not paths and _DESKTOP.search(clean):
        return clean, paths, outputs
    if not paths and not explicit and (loaded or not re.fullmatch(r".{1,48}(?:公司|集团|厂)(?:\s*\d{4}年度?)?", clean)):
        return None
    if loaded and paths and not explicit and not local and (clean or outputs):
        return None
    return clean.rstrip("？?"), paths, outputs


def _filters(text):
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"(?:我的)?(?:账套|数据)(?:位置)?(?:就)?在鼎信诺(?:里面|里边|里|中)?", "鼎信诺", text)
    text = re.sub(r"^(?:请|你|自己|去|帮我|看一下|看看|打开|找一下|查一下)+(?=鼎信诺)", "", text)
    text = re.sub(r"鼎信诺(?:里面|里边|里|中)?(?:[，,：:]是?)?(?:帮我)?(?:找一下|找|看看|查看)?", "鼎信诺", text)
    text = re.sub(r"(?:，|,)?(?:请|你|帮我|直接|自己|自动|去)*(?:看一下|看看|找一下|查一下|去看|去找)$", "", text)
    text = re.sub(r"(?:TB)?模板(?:位置|路径)?[在是为：:]*", "", text, flags=re.I)
    text = re.sub(r"^(?:我的)?(?:账套|数据)(?:位置|路径|目录)?[在是为：:]+", "", text)
    period = re.search(r"(?<!编号)(?<!\d)((?:19|20|21)\d{2})(?!\d)(?:年度?|[./-])?(?:(\d{1,2})月?)?", text)
    year = month = None
    if period:
        year, month = int(period[1]), int(period[2]) if period[2] else None
        text = text[:period.start()] + text[period.end():]
    name = re.sub(r"^(?:我要|我想|请|麻烦|帮我|直接|把|从|用|使用|切换到|切换|换成|换到|打开|连接|选择|读取|读一下|"
                  r"找一下|查找|自动匹配|匹配|一下|"
                  r"导入|鼎信诺(?:里面|里|中)?的?|账套(?:名称|名|编号)?[是为在：:]?|数据(?:位置|目录|在)[是为在：:]?)+", "", text)
    name = re.sub(r"(?:账套|，|,|。|并|然后|自动匹配|匹配|填(?:写|列)?|模板|TB|只|仅|期初|期末|与|和|一下|的|用)+$",
                  "", name, flags=re.I)
    return name.strip('「」“”"：:'), year, month


def find_subjects(text, folder, install, known):
    name, year, month = _filters(text)
    if folder:
        projects = dxn.projects_at(folder)
    else:
        projects = list(dict.fromkeys([*known, *dxn.scan_projects(install)]))
    if not projects:
        raise ValueError("没有找到鼎信诺项目。请拖入含 data 和财务报表底稿的项目文件夹，或发送其完整路径。")
    subjects, choices, failures = {}, [], []
    for project in projects:
        try:
            subjects[project] = dxn.list_subjects(str(project))
        except (ValueError, OSError) as exc:
            failures.append(f"{project.name} · {exc}")
            continue
        for item in subjects[project]:
            if year is not None and item.year != year or month is not None and item.month != month:
                continue
            names = tuple(re.sub(r"\s+", "", value).casefold() for value in (item.name, project.name))
            exact = not name or name.casefold() in names or name == item.ledger_id
            if exact or (not name.isdecimal() and any(name.casefold() in value for value in names)):
                choices.append((item, exact))
    return subjects, choices, failures


def _say(app, message):
    agent_ui._live_status(app)
    agent_ui._append_message(app, "agent", message)


def _error(app, reason):
    agent_ui._live_status(app)
    app.agent_state_var.set("等待核对")
    agent_ui._append_message(app, "warning", str(reason))


def _ask(app, question, options, done):
    agent_ui._live_status(app)
    owner = agent_ui._conversation_key(app)

    def answer(value):
        if not value:
            app.ledger_pending = owner, question, options, done
            _say(app, "已暂停。这次对话里回复「继续」即可接着匹配。")
        elif app.busy or owner != agent_ui._conversation_key(app):
            _error(app, "账套或设置发生变化，请重新发起匹配。")
        else:
            agent_ui._append_message(app, "me", value)
            done(value)

    agent_ui.prompt_question(app, question, options, answer, cancel_text="稍后处理", notify=False)


def resume(app):
    owner, *args = app.ledger_pending
    app.ledger_pending = None
    if owner != agent_ui._conversation_key(app):
        return _error(app, "账套或设置发生变化，请重新发起匹配。")
    subject = app.loaded_subject
    if isinstance(subject, excel_source.ExcelSubject):
        return app._async("正在核验来源…", lambda: excel_source.verify(subject),
                          lambda _: _ask(app, *args), on_error=lambda exc: _error(app, exc))
    _ask(app, *args)


def _choose(app, question, labels, done, offset=0):
    options = [f"{i + 1}. {name}" for i, name in enumerate(labels)]
    page = options[offset:offset + 5]
    if len(options) > 5:
        page.append("下一页" if offset + 5 < len(options) else "回到首页")

    def selected(value):
        ordinal = re.fullmatch(r"(?:选|用)?第?([一二三四五六七八九两]|\d+)个?", value)
        if ordinal:
            value = ordinal[1].replace("两", "二")
            if not value.isdecimal():
                value = str("一二三四五六七八九".index(value) + 1)
        if value in options:
            return done(options.index(value))
        if value.isdecimal() and len(value) <= 3 and 1 <= int(value) <= len(labels):
            return done(int(value) - 1)
        if value in page:
            return _choose(app, question, labels, done, offset + 5 if value == "下一页" else 0)
        key = value.removesuffix("年") if re.fullmatch(r"\d{4}年", value) else value
        hits = [i for i, label in enumerate(labels) if key.casefold() in label.split(" · ")[0].casefold()
                or key.casefold() == label.casefold()]
        if len(hits) == 1:
            return done(hits[0])
        _error(app, "没能唯一识别，请选择一项或回复序号。")
        _choose(app, question, labels, done, offset)

    _ask(app, question, page, selected)


def browse(app):
    paths = filedialog.askopenfilenames(parent=app, title="选择余额表、序时簿或 TB 模板",
                                        filetypes=[("Excel 工作簿", "*.xls *.xlsx *.xlsm")])
    if paths:
        drop(app, [Path(path) for path in paths])


def discover(app, message="查找鼎信诺账套"):
    workspace.navigate(app, "agent")
    if app.agent_running or app.busy or app.agent_prompt_active is not None:
        return
    agent_ui._append_message(app, "me", message)
    start(app, message, [], [])


def drop(app, paths):
    if app.agent_running or app.busy or app.agent_prompt_active is not None or app.grab_current():
        app.status_var.set("请先完成当前操作或回答对话中的问题，再拖入文件。")
        return
    workspace.navigate(app, "agent")
    agent_ui._append_message(app, "me", "\n".join(path.name or str(path) for path in paths))
    start(app, "", paths, [])


def _desktop():
    # Windows 可能将桌面重定向到其他盘符或 OneDrive。
    import ctypes
    if hasattr(ctypes, "windll"):
        path = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, path) == 0 and path.value:
            return Path(path.value)
    return Path.home() / "Desktop"


def _from_desktop(app, text, period):
    def search():
        year = re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)", text)
        return sorted(p for p in _desktop().iterdir() if p.suffix.lower() in {".xls", ".xlsx"}
                      and not p.name.startswith(("~", ".")) and "余额表" in p.stem
                      and (not year or year[0] in p.stem) and not p.is_symlink() and p.is_file())

    def found(files):
        def read(index):
            _say(app, f"在桌面找到「{files[index].name}」。")
            _files(app, [files[index]], period)

        if not files:
            return _error(app, "桌面上没有找到符合条件的余额表。可以直接拖入文件或发送完整路径。")
        if len(files) == 1:
            return read(0)
        _choose(app, "桌面上有多份余额表，要读取哪一份？", [p.name for p in files], read)

    agent_ui._live_status(app, "正在查找余额表…")
    app._async("正在查找桌面余额表…", search, found, on_error=lambda exc: _error(app, exc))


def start(app, text, paths, outputs):
    templates = [p for p in paths if p.suffix.lower() in {".xlsx", ".xlsm"}]
    folders = [p for p in paths if p not in templates]
    if outputs:
        return _error(app, "请先发送账套和模板进行本地匹配。确认后再单独指定副本保存位置。")
    batch = len(paths) > 1 and all(p.suffix.lower() in {".xls", ".xlsx", ".xlsm"}
                                   and p.name != "财务报表底稿.xls" for p in paths)
    if len(paths) > 3 or not batch and (len(folders) > 1 or len(templates) > 1):
        return _error(app, "请提供一个鼎信诺项目或一套企业 Excel，可附一份 TB 模板。")
    template = templates[0] if templates else None
    folder = folders[0] if folders else None
    period = agent_ui._requested_period(re.sub(r"匹配\s*(?:TB|模板)?", "核对", text, flags=re.I))
    app.agent_paper_request = None
    app.annual_requested = agent_ui._annual_request(text)
    app.annual_local = agent_ui._local_only(text)
    app.annual_trial = app.annual_requested and "试跑" in text
    app.annual_letters = agent_ui._letter_request(text)
    app.letters_only = bool(app.annual_letters and not app.annual_requested)
    if app.letters_only:
        app.annual_local = app.annual_trial = app.annual_requested = True
    app.trial_snapshot = None
    app.annual_deepseek = bool(re.search("deepseek", text, re.I))

    def proceed():
        app.ledger_pending = None
        if not paths and _DESKTOP.search(text):
            return _from_desktop(app, text, period)
        if batch:
            return _files(app, paths, period)
        if (len(paths) == 1 and paths[0].suffix.lower() in {".xls", ".xlsx"}
                and paths[0].name != "财务报表底稿.xls" and not re.search("鼎信诺|公司|集团|厂", text)
                and ("账套" not in text or not _filters(text)[0] or "余额表" in text)):
            return _files(app, paths, period)
        current = _MATCH.fullmatch(re.sub(r"\s+", "", text))
        if not folder and (current or template and not re.search("鼎信诺|账套|公司|集团|厂", text)):
            if not app.loaded_subject:
                return _error(app, "请同时提供鼎信诺项目文件夹或账套名。")
            return _match(app, template, period)
        install = app.install_var.get().strip()
        known = tuple(app.projects)
        agent_ui._live_status(app, "正在查找账套…")

        def found(result):
            projects, choices, failures = result
            if failures:
                _error(app, f"{len(failures)} 个项目未能识别。{failures[0]}")
            if not choices:
                return _error(app, "没有符合条件的账套。请核对名称、账套编号和期间，或直接发送项目路径。")

            def read(index):
                subject = choices[index][0]
                # Windows 短路径与展开路径可能不同，沿用此次发现该主体的项目键。
                project = next(path for path, items in projects.items() if subject in items)
                if app.annual_requested:
                    if template:
                        return _error(app, "请先单独匹配模板，再生成底稿。")
                    return agent_ui._dxn_trial(app, subject, install, app.annual_letters,
                                               only_letters=app.letters_only, local=app.annual_local)
                agent_ui._live_status(app, "正在读取副本…")

                def loaded(rows):
                    if not rows:
                        return _error(app, "没有读到科目，未切换账套。")
                    app._on_projects(projects, selected=project)
                    app._on_subjects(projects[project], selected=subject)
                    app._on_ledger(rows, subject)
                    _match(app, template, period)

                def read_current():
                    if subject not in dxn.list_subjects(subject.project_path):
                        raise ValueError("项目底稿已变化，请重新选择账套。")
                    return dxn.read_ledger(subject, install, app._thread_log)

                app._async("正在复制并校验账套…", read_current, loaded, on_error=lambda exc: _error(app, exc))

            if len(choices) == 1 and choices[0][1] and not failures:
                return read(0)
            _choose(app, "要读取哪个账套？可以回复序号、公司名或期间。",
                    [f"{s.label} · {s.project_path}" for s, _ in choices], read)

        query = text
        if app.annual_requested:
            query = re.split(r"[，,。；;]|(?:并|然后)?(?:用DeepSeek|本地|试跑|生成|制作|编制)", text, maxsplit=1, flags=re.I)[0]
        app._async("正在查找账套…", lambda: find_subjects(query, folder, install, known), found,
                   on_error=lambda exc: _error(app, exc))

    if app.scan is not None and not app.annual_trial:
        _ask(app, "重新匹配将清除当前 TB 复核选择，是否继续？", ["继续匹配"],
             lambda value: proceed() if value == "继续匹配" else _say(app, "已保留当前结果。"))
    else:
        proceed()


def _companion_files(path, role):
    """只查找同目录、文件名符合导出习惯的候选。绝不按时间或目录顺序取第一份。"""
    pattern = r"(?:凭证)?序时[账帐簿薄]" if role == "balance" else "科目余额表"
    year = re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)", path.stem)
    candidates = []
    for item in path.parent.iterdir():
        if (item == path or item.suffix.lower() not in {".xls", ".xlsx"} or item.name.startswith(("~", "."))
                or not re.search(pattern, item.stem) or item.is_symlink() or not item.is_file()):
            continue
        years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", item.stem)
        if year and years and years != [year[0]]:
            continue
        candidates.append(item)
    return sorted(candidates)


def _files(app, paths, period):
    def inspect():
        files = {}
        for path in paths:
            role = "template" if path.suffix.lower() == ".xlsm" else excel_source.file_role(path)
            if role in files:
                raise ValueError("识别到同类型的文件。请一次提供一份余额表、一份序时簿和一份 TB 模板。")
            files[role] = path
        template = files.pop("template", None)
        if template and (template.suffix.lower() == ".xls" or re.search("科目余额表|序时簿", template.stem)):
            raise ValueError("未识别到企业导出表头，请检查余额表或序时簿的格式。")
        if len(files) == 1:
            role, path = next(iter(files.items()))
            return template, files, _companion_files(path, role)
        return template, files, []

    def identified(result):
        template, files, candidates = result
        trial = getattr(app, "annual_trial", False) is True
        if trial and (template or len(files) < 2 and not candidates):
            return _error(app, "独立试跑需要同年度的余额表和序时簿，暂不使用外部模板。当前账套未更改。")
        if not files:
            if not app.loaded_subject:
                return _error(app, "请把 TB 模板和余额表一起拖入，或先告诉我鼎信诺账套名。")
            return _match(app, template, period)
        if len(files) == 2:
            return _excel(app, [files["balance"], files["journal"]], period, template)
        role, path = next(iter(files.items()))

        def select(index):
            if index == len(candidates):
                return _balance_only(app, path, period, template)
            other = candidates[index]
            pair = [path, other] if role == "balance" else [other, path]
            _excel(app, pair, period, template, fallback=path if role == "balance" and not trial else None)

        if not candidates and role == "journal":
            subject = app.loaded_subject
            if isinstance(subject, excel_source.ExcelSubject) and not subject.source_path:
                return _excel(app, [Path(subject.project_path), path], period, template)
            return _error(app, "识别到凭证序时簿。请把同年度科目余额表放到同一目录，或一起拖入两份表。")
        if len(candidates) <= 1:
            return select(0)
        labels = [p.name for p in candidates]
        if role == "balance" and not trial:
            labels.append("仅使用余额表")
        _choose(app, "同一目录有多份候选，哪份与这张表配套？", labels, select)

    agent_ui._live_status(app, "正在识别文件…")
    app._async("正在识别 Excel…", inspect, identified, on_error=lambda exc: _error(app, exc))


def _balance_only(app, path, period, template):
    def checked(source):
        years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", path.stem)
        year = int(years[0]) if len(years) == 1 else 0
        _say(app, f"余额表的 {len(source.accounts)} 个末级科目已通过发生额和借贷合计检查。"
             "可以先查余额、匹配 TB，暂时无法查凭证。")
        question = (f"这是哪家公司的 {year} 年全年余额表？请回复公司全称。年度有误时可一并更正。"
                    if year else "请告诉我公司全称和完整年度，例如「星河公司 2025年」。")

        def identity(reply):
            hit = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)\s*年度?", reply)
            if not hit:
                hit = re.search(r"(?:^|\s)((?:19|20)\d{2})$", reply)
            company = (reply[:hit.start()] + reply[hit.end():] if hit else reply).strip(" ，,。")
            if (not company or not (hit or year) or company in {"是", "确认", "好的", "取消", "继续"}
                    or company.isdecimal() or re.search(r"[\\/？?]", company)):
                return _ask(app, question, [], identity)
            source.company, source.year = company, int(hit[1]) if hit else year
            _confirm_excel(app, source, period, template)
        _ask(app, question, [], identity)

    app._async("正在校验全年余额表…", lambda: excel_source.balance_preview(path), checked,
               on_error=lambda exc: _error(app, exc))


def _excel(app, paths, period, template, fallback=None):
    def failed(exc):
        _error(app, exc)
        if fallback and isinstance(exc, (OSError, ValueError)) and "发生变化" not in str(exc):
            _ask(app, "这两份表未能配对。要单独核对余额表吗？", ["仅使用余额表"],
                 lambda answer: _balance_only(app, fallback, period, template) if answer == "仅使用余额表" else None)

    def verify_pair():
        source = excel_source.preview(*paths, detect_order=True)
        for path in paths:
            years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", path.stem)
            if years and set(years) != {str(source.year)}:
                raise ValueError(f"序时簿的实际年度为 {source.year}，与「{path.name}」不一致，未自动配对。")
        return source

    agent_ui._live_status(app, "正在核对发生额…")
    app._async("正在核对企业 Excel…", verify_pair,
               lambda source: _confirm_excel(app, source, period, template), on_error=failed)


def _confirm_excel(app, source, period, template, choices=None, approved=()):
    """原表明确的标准科目直接采用。其余只提问缺口，按批保留已确认的答复。"""
    choices = choices or source.suggestions()

    annual = getattr(app, "annual_requested", False) is True
    def loaded(result, *, authorized=False, client=None):
        excel_ui.activate(app, source, *result)
        app.annual_requested = False
        if annual and app.loaded_subject.source_path:
            if template:
                app.template_var.set(str(template))
            if period:
                app.period_var.set(period)
            extra = getattr(app, "annual_letters", None)
            return agent_ui._annual_job(app, authorized=authorized, approved_client=client,
                                        **({"letters": extra} if extra else {}))
        _match(app, template, period)

    if annual and not approved and len(source.fingerprints) == 2:
        return excel_ui.annual_pair(app, source, template, loaded)
    missing = [code for code, (name, _, _) in choices.items() if not name]
    pending = [code for code, (name, _, _) in choices.items() if code not in approved
               and (code not in source.names or excel_source.needs_review(code, name))]
    if not approved and len(source.fingerprints) == 2 and (
            source.unmatched or missing or (pending and app.store and app.store.data.get("ai_enabled"))):
        agent_ui._live_status(app)
        return excel_ui.review_pair(app, source, on_loaded=loaded)
    if not pending:
        agent_ui._live_status(app, "正在汇总科目…")
        return app._async("正在校验 Excel 来源…", lambda: source.confirm(choices), loaded,
                          on_error=lambda exc: _error(app, exc))

    group = (missing or pending)[:6]
    if missing:
        hints = {code: source.root_hint(code) for code in group}
        lines = [f"{code}  " + (f"建议「{name}」" if name else "请补充") for code, name in hints.items()]
        question = (f"还有 {len(missing)} 个一级科目缺少原始名称，建议名需核对。\n" + "\n".join(lines)
                    + f"\n可回复「{group[0]} 科目名称」，多项用逗号分隔。")
        options = ["采用本组建议名"] if any(hints.values()) else []
    else:
        lines = [f"{code}  {choices[code][0]}{'（非原表名称）' if code not in source.names else ''}"
                 f"  ·  {choices[code][1]}  ·  {'损益' if choices[code][2] else '非损益'}" for code in group]
        question = (f"还有 {len(pending)} 个科目需要确认。这组按以下建议处理吗？\n" + "\n".join(lines)
                    + f"\n要修改方向和类别，可回复「{group[0]} 借 非损益」。")
        options = ["按建议继续"]

    def selected(value):
        if value == "查看导入明细":
            return excel_ui.Review(app, source, on_loaded=loaded, choices=choices)
        accepted = set(approved)
        updates = {}
        if missing and value == "采用本组建议名" and value in options:
            updates = {code: (name, *choices[code][1:]) for code, name in hints.items() if name}
        elif not missing and value in {"按建议继续", "确认导入", "确认", "是", "正确", "继续", "好的", "可以"}:
            accepted.update(group)
        else:
            for part in re.split(r"[,，;；、\n]", value):
                hit = re.fullmatch(r"\s*(\d{4})[\s:：]+([^/]+?)\s*", part)
                if not hit or hit[1] not in group or hit[1] in updates or not hit[2].strip():
                    _error(app, "请按提示回复这组科目的编码和内容。")
                    return _ask(app, question, options, selected)
                code, detail = hit.groups()
                change = re.fullmatch(r"([借贷])方?\s*(非损益|损益)", detail)
                if code not in source.names and not change:
                    updates[code] = (detail, *choices[code][1:])
                else:
                    if not change or not choices[code][0]:
                        _error(app, "请先补充缺失名称，修改分类时需同时说明借贷方向和损益类别。")
                        return _ask(app, question, options, selected)
                    updates[code] = (choices[code][0], change[1], change[2] == "损益")
                    accepted.add(code)
        _confirm_excel(app, source, period, template, {**choices, **updates}, accepted)

    options.append("查看导入明细")
    _ask(app, question, options, selected)


def report_reply(app, text):
    """预览归属的批量答复只在本机解析，未确认部分保持待核。"""
    reports = getattr(app, "account_reports", {})
    first = re.match(r"(\d+)(?:[\s:：]|$)", text)
    return bool(first and reports.get(first[1]) == "待确认")


def assign_reports(app, text):
    papers = audit_index.resolve_papers(app.paper_library)
    updates = {}
    for part in re.split(r"[,，;；、\n]", text):
        hit = re.fullmatch(r"\s*(\d+)[\s:：]+(.+?)\s*", part)
        if not hit or app.account_reports.get(hit[1]) != "待确认" or hit[1] in updates:
            return _error(app, "请一次回复一组待确认的编码和报表项目，多组用逗号分开。本次未修改。")
        hits = [p for p in papers if hit[2] in (p.index_no, p.name)]
        if len(hits) != 1:
            return _error(app, f"无法唯一识别「{hit[2]}」。请发完整的报表项目名或底稿索引号。本次未修改。")
        updates[hit[1]] = hits[0].name

    def apply(_):
        app.account_reports.update(updates)
        workspace._fill_accounts(app)
        _say(app, "已更新本次账套预览中的建议归属。\n" +
             "、".join(f"{code} → {name}" for code, name in updates.items()) +
             "。TB 取数和底稿仍按各自的规则复核。")
        report_question(app)
        agent_ui.ledger_actions(app)

    subject = app.loaded_subject
    app._async("正在核验来源…", lambda: excel_source.verify(subject), apply,
               on_error=lambda exc: _error(app, exc))


def report_question(app):
    pending = [row for row in app.rows if row.level == 1 and app.account_reports.get(row.code) == "待确认"]
    if not pending:
        return
    fields = "、".join(f"{r.code} {r.name}" for r in pending[:4])
    _say(app, f"还有 {len(pending)} 项待确认。{fields} 应归到哪些报表项目？\n"
         f"可回复「{pending[0].code} 报表项目名」，多项用逗号分隔。仅用于本次预览，也可先跳过。")


def _match(app, template, period):
    if period:
        app.period_var.set(period)
    if template:
        if str(template) != app.template_var.get():
            app.unit_var.set("自动")
        app.agent_template_subject = app.loaded_subject
        app.template_var.set(str(template))
    subject = app.loaded_subject
    if not app.template_var.get().strip():
        reports = app.account_reports
        matched = sum(value != "待确认" for value in reports.values())
        groups = len(set(reports.values()) - {"待确认"})
        note = ""
        if isinstance(subject, excel_source.ExcelSubject):
            note = (f"已核对「{Path(subject.source_path).name}」的发生额。" if subject.source_path
                    else "仅使用余额表，尚未核对凭证。")
        summary = (f"### {subject.name} · {subject.year} 年 {subject.month} 月\n"
                   f"已读取 {len(app.rows)} 个科目，其中 **{matched} 个一级科目** 已匹配到 {groups} 个报表项目。")
        _say(app, summary + ("\n" + note if note else ""))
        if isinstance(subject, excel_source.ExcelSubject) and subject.source_path:
            _say(app, "可以直接说「生成全套底稿」。我会一并生成账面 TB，把归属不明的项目列入待核清单。")
        else:
            report_question(app)
        app.agent_state_var.set("已读取账套")
        agent_ui.ledger_actions(app)
        return

    def preview(value):
        scan, results = value
        issues = workbook.template_context_issues(scan, app.loaded_subject.name)

        def accept():
            app._on_scanned(value)
            _review(app, [i for i, r in enumerate(results) if r.status == "ambiguous" and r.sources
                          and r.target.basis == "book" and r.method != "cash_rollup"])

        if issues:
            _ask(app, "".join(issues) + " 是否只借用模板格式？", ["按当前账套继续"],
                 lambda reply: accept() if reply == "按当前账套继续" else _say(app, "请重新发送模板。"))
        else:
            accept()

    def scanned(value):
        scan, results = value
        if not results:
            return _error(app, "\n".join(scan.warnings) or "模板中没有可以匹配的字段。")
        if app.unit_var.get() == "自动" and any("未识别到金额单位" in w for w in scan.warnings):
            def unit(reply):
                if reply not in ("元", "千元", "万元", "亿元"):
                    return scanned(value)
                app.unit_var.set(reply)
                if reply == scan.unit:
                    preview(value)
                else:
                    _match(app, None, "")
            return _ask(app, "模板没有标明金额单位。应按哪个单位匹配？", ["元", "千元", "万元", "亿元"], unit)
        preview(value)

    agent_ui._live_status(app, "正在匹配 TB…")
    app._recognize(preview=scanned, on_error=lambda exc: _error(app, exc))


def _review(app, pending):
    if not pending:
        matched = sum(r.status == "matched" for r in app.results)
        unresolved = [r for r in app.results if matching.tb_review_item(r, app.rows)]
        _say(app, f"### {app.scan.path.name} · {app.scan.unit}\n"
             f"已匹配 **{matched} 个字段**，{len(unresolved)} 项待复核。原文件未改动。")
        if unresolved:
            _say(app, "\n".join(f"• {r.target.id} {r.target.label} · {r.reason}" for r in unresolved[:5]))
        app.agent_state_var.set("本地匹配完成")
        agent_ui.ledger_actions(app)
        return
    index = pending[0]
    result = app.results[index]
    target = result.target

    # 仅合并同一行、候选和业务含义完全相同的期初期末。仍分别计算、校验每个单元格。
    def key(item):
        t = item.target
        return (t.sheet, re.sub(r"^[A-Z]+", "", t.cell), t.label, t.parent, t.index_code,
                t.basis, t.measure, t.statement, t.unit_factor, t.balance_side, t.occurrence_scope,
                t.presentation_direction, t.component, tuple(row.code for row in item.sources))

    group_key = key(result)
    group = [i for i in pending if key(app.results[i]) == group_key]
    if len(group) != 2 or {app.results[i].target.period for i in group} != {"opening", "ending"}:
        group = [index]
    period = "期初" if target.period == "opening" else "期末"
    labels = [f"{row.code} · {row.path or row.name}" for row in result.sources]

    if len(group) == 2:
        period = "期初和期末"
    remaining = [i for i in pending if i not in group]

    def confirm(choice):
        if choice < len(labels):
            for i in group:
                item = app.results[i]
                checked = matching.resolve_match(item.target, [item.sources[choice]], method="manual", rows=app.rows)
                if checked.status == "matched":
                    app.results[i] = checked
                else:
                    _error(app, checked.reason)
            matching.validate_claims(app.results)
            app._refresh_tree()
        _review(app, [] if choice > len(labels) else remaining)

    options = labels + ["此项留待复核"]
    if remaining:
        options.append("其余全部留待复核")
    _choose(app, f"{target.sheet} · {target.parent} {target.label}（{period}）应取哪个科目？\n"
            f"{result.reason}。如需合并多项，请留待复核。", options, confirm)

import os
import re
import sqlite3


def _default_db_dir():
    configured = os.environ.get("DB_DIR", "").strip()
    if configured:
        return os.path.abspath(configured)
    if os.path.isdir("/data"):
        return "/data"
    render_dir = "/opt/render/project/src/data"
    if os.path.isdir(render_dir):
        return render_dir
    return os.path.dirname(os.path.abspath(__file__))


DB_DIR = _default_db_dir()
os.makedirs(DB_DIR, exist_ok=True)
DB = os.path.join(DB_DIR, "olympiad_tasks.db")


def init_db():
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER NOT NULL,
            task_text TEXT,
            task_file_id TEXT,
            answer_text TEXT,
            answer_file_id TEXT,
            title TEXT,
            authors TEXT,
            tags TEXT,
            olympiad TEXT,
            year INTEGER,
            language TEXT,
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(tasks)")}
    if "task_text_ocr" not in columns:
        cursor.execute("ALTER TABLE tasks ADD COLUMN task_text_ocr TEXT")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS ai_search_bans (
            user_id INTEGER PRIMARY KEY,
            reason TEXT,
            created_by INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS ai_search_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            query_excerpt TEXT NOT NULL,
            reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()


# отправляет в бд все заполненные юзером данные, использовать на кнопку
# отправить на модерацию или чет такое
def add_task(sender_id, title=None, task_text=None, task_file_id=None,
             answer_text=None, answer_file_id=None, authors=None,
             tags=None, olympiad=None, year=None, language=None):
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute(
        '''
        INSERT INTO tasks (
            sender_id, title, task_text, task_file_id,
            answer_text, answer_file_id,
            authors, tags, olympiad, year, language
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            sender_id, title, task_text, task_file_id,
            answer_text, answer_file_id, authors, tags,
            olympiad, year, language
        )
    )
    conn.commit()
    conn.close()


# выдает список всех сущ-их авторов задач
def dai_authors():
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT authors FROM tasks WHERE authors IS NOT NULL AND status = 'approved'")
    all_authors = cursor.fetchall()
    conn.close()
    set_authors = set()
    for au in all_authors:
        au_s = au[0]
        au_s = au_s.split(',')
        for sl in au_s:
            clean_sl = sl.strip()
            if clean_sl:
                set_authors.add(clean_sl)
    return list(set_authors)


# выдает список сущ-их тэгов
def dai_tags():
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT tags FROM tasks WHERE tags IS NOT NULL AND status ='approved'")
    all_tags = cursor.fetchall()
    conn.close
    set_tags = set()
    for ta in all_tags:
        ta_s = ta[0]
        ta_s = ta_s.split(',')
        for sl in ta_s:
            clean_sl = sl.strip().lower()
            if clean_sl:
                set_tags.add(clean_sl)
    return list(set_tags)


# выдает список сущ-их языков
def dai_lang():
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT language FROM tasks WHERE language IS NOT NULL AND status ='approved'")
    all_lang = cursor.fetchall()
    conn.close
    set_lang = set()
    for la in all_lang:
        la_s = la[0]
        la_s = la_s.split(',')
        for sl in la_s:
            clean_sl = sl.strip().lower()
            if clean_sl:
                set_lang.add(clean_sl)
    return list(set_lang)


# отдаст список словарей с id и всем остальным мета задач
# которые ожидают одобрения админов
def sptasks_na_odobrenie():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, title, olympiad, year FROM tasks "
        "WHERE status = 'pending'"
    )
    na_ids = cursor.fetchall()
    sp_ids = []
    for sl in na_ids:
        sp_ids.append(dict(sl))
    conn.close
    return sp_ids


# одобрение задачи (по id)
def odobrenie(task_id):
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute("SELECT sender_id FROM tasks WHERE id = ?", (task_id,))
    sender = cursor.fetchone()
    cursor.execute(
        "UPDATE tasks SET status = 'approved' WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()
    if sender:
        return sender[0]
    else:
        return None


# удаление задачи (по id)
def udalenie(task_id):
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute("SELECT sender_id FROM tasks WHERE id = ?", (task_id,))
    sender = cursor.fetchone()
    cursor.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()
    if sender:
        return sender[0]
    else:
        return None


# отдаст в виде словаря строку со всеми данными задачи по ее id
def vivod_na_check(task_id):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
    sl = cursor.fetchone()
    conn.close
    if sl:
        return dict(sl)
    else:
        return None


# отдаст в виде списка словарей все данные задач (1 и больше) по одному
# названию
def task_po_title(tasks_title):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM tasks WHERE title = ?", (tasks_title,))
    all_tasks_title = cursor.fetchall()
    sp_tasks_title = []
    for sl in all_tasks_title:
        sp_tasks_title.append(dict(sl))
    conn.close
    return sp_tasks_title


# вытаскивает в виде списка словарей все задачи одной олимпиады
def task_po_olimp(tasks_olimp):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM tasks WHERE olympiad = ?", (tasks_olimp,))
    all_tasks_olimp = cursor.fetchall()
    sp_tasks_olimp = []
    for sl in all_tasks_olimp:
        sp_tasks_olimp.append(dict(sl))
    conn.close
    return sp_tasks_olimp


# вытакивает в виде списка словарей все задачи одного года
def task_po_year(tasks_year):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM tasks WHERE year = ?", (tasks_year,))
    all_tasks_year = cursor.fetchall()
    sp_tasks_year = []
    for sl in all_tasks_year:
        sp_tasks_year.append(dict(sl))
    conn.close
    return sp_tasks_year

# поиск в который на вход пожалуйста сделайте списки во всех переменных


def top_search(
        ztitle=None,
        zauthors=None,
        ztags=None,
        zolymp=None,
        zyear=None,
        zlang=None):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM tasks WHERE status = 'approved'")
    all_t = cursor.fetchall()
    conn.close()
    sp_matches = []
    for task in all_t:
        matches = 0
        if (ztitle and task['title']):
            for tit in ztitle:
                if tit == task['title']:
                    matches += 1
                    break
        if (zolymp and task['olympiad']):
            for ol in zolymp:
                if ol == task['olympiad']:
                    matches += 1
                    break
        if (zyear and task['year']):
            for ye in zyear:
                if str(ye) == str(task['year']):
                    matches += 1
                    break
        if (zauthors and task['authors']):
            sp_authors = []
            for sl in task['authors'].split(','):
                sp_authors.append(sl.strip())
            for au in zauthors:
                if str(au) in sp_authors:
                    matches += 1
        if (ztags and task['tags']):
            sp_tags = []
            for sl in task['tags'].split(','):
                sp_tags.append(sl.strip())
            for tag in ztags:
                if tag in sp_tags:
                    matches += 1
        if (zlang and task['language']):
            sp_langs = []
            for sl in task['language'].split(','):
                sp_langs.append(sl.strip())
            for lan in zlang:
                if lan in sp_langs:
                    matches += 1
        if matches >= 1:
            di_task = dict(task)
            di_task['matches'] = matches
            sp_matches.append(di_task)

    sp_matches.sort(key=lambda x: x['matches'], reverse=True)
    return sp_matches[:5]


# редактирует любую ячейку задачи по ее id и указанию столбца для
# редактирования
def redaktor(task_id, stolb, new):
    real_stolbs = [
        'task_text',
        'answer_text',
        'title',
        'authors',
        'tags',
        'olympiad',
        'year',
        'language']
    if stolb in real_stolbs:
        conn = sqlite3.connect(DB)
        cursor = conn.cursor()
        cursor.execute(
            f"UPDATE tasks SET {stolb} = ? WHERE id = ?", (new, task_id))
        conn.commit()
        conn.close
    else:
        print(f'Нет столбца с именем {stolb}')


# хз надо или нет но эта функци выводит просто список словарей с данными
# всех вообще задач (и одобренных и нет)
def dai_all():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM tasks")
    all_tasks = cursor.fetchall()
    sp_all_tasks = []
    for sl in all_tasks:
        sp_all_tasks.append(dict(sl))
    conn.close()
    return sp_all_tasks


# выдает список названий задач без повторов, учитывает пробелы (берет
# название за строку)
def dai_titles():
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT title FROM tasks WHERE title IS NOT NULL AND status = 'approved'")
    all_titles = cursor.fetchall()
    conn.close()
    set_titles = set()
    for ti in all_titles:
        clean_ti = ti[0].strip()
        if clean_ti:
            set_titles.add(clean_ti)
    return list(set_titles)

# выдает список названий олимпиад без повторов, учитывает пробелы


def dai_olympiads():
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT olympiad FROM tasks WHERE olympiad IS NOT NULL AND status = 'approved'")
    all_olymp = cursor.fetchall()
    conn.close()
    set_olymp = set()
    for ol in all_olymp:
        clean_ol = ol[0].strip()
        if clean_ol:
            set_olymp.add(clean_ol)
    return list(set_olymp)

# выдает список лет


def dai_years():
    conn = sqlite3.connect(DB)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT year FROM tasks WHERE year IS NOT NULL AND status = 'approved'")
    all_years = cursor.fetchall()
    conn.close()

    set_years = set()
    for ye in all_years:
        if ye[0] is not None:
            set_years.add(ye[0])
    return list(set_years)


# выдает список задач
# на один язык
def task_po_lang(lang):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        '''
        SELECT id, title, language FROM tasks
        WHERE language LIKE ? AND status = "approved"
        ''',
        (f"%{lang}%",)
    )
    all_tasks = cursor.fetchall()
    sp_tasks = []
    for sl in all_tasks:
        sp_tasks.append(dict(sl))
    conn.close()
    return sp_tasks


# выдает список задач с определенным тегом
def task_po_tag(tag):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute('''
        SELECT id, title, language FROM tasks WHERE tags LIKE ? AND status = "approved"
        ''', (f"%{tag}%",)
    )
    all_tasks = cursor.fetchall()
    sp_tasks = []
    for sl in all_tasks:
        sp_tasks.append(dict(sl))
    conn.close()
    return sp_tasks


# выдает список задач с одним автором
def task_po_author(author):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute('''
        SELECT id, title, language FROM tasks WHERE authors LIKE ? AND status = "approved"
                   ''', (f"%{author}%",)
                   )
    all_tasks = cursor.fetchall()
    sp_tasks = []
    for sl in all_tasks:
        sp_tasks.append(dict(sl))
    conn.close()
    return sp_tasks


def task_po_id(tasks_id):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        "SELECT task_text, task_file_id, answer_text, answer_file_id FROM tasks WHERE id = ?",
        (tasks_id,
         ))
    task = cursor.fetchone()
    conn.close()
    if task:
        if task['task_text']:
            my_task_text = task['task_text']
        else:
            my_task_text = task['task_file_id']
        if task['answer_text']:
            my_task_answer = task['answer_text']
        else:
            my_task_answer = task['answer_file_id']
        return my_task_text, my_task_answer
    else:
        return None


def change_status(task_id):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE tasks SET status = 'pending' WHERE id = ?", (task_id,))
    conn.commit()
    conn.close


def filter_by_params(name=None, authors=None, tags=None, olympiad=None, year=None, language=None):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    conditions = []
    params = []

    if name and str(name).lower() != "null":
        conditions.append("title LIKE ?")
        params.append(f"%{name}%")
    if authors:
        for a in authors:
            conditions.append("authors LIKE ?")
            params.append(f"%{a}%")
    if tags:
        for t in tags:
            conditions.append("tags LIKE ?")
            params.append(f"%{t}%")
    if olympiad:
        for o in olympiad:
            conditions.append("olympiad LIKE ?")
            params.append(f"%{o}%")
    if year and str(year).lower() != "null":
        conditions.append("year = ?")
        params.append(int(year))
    if language:
        for l in language:
            conditions.append("language LIKE ?")
            params.append(f"%{l}%")

    if conditions:
        sql = (
            f"SELECT id, title, authors, olympiad, year, language, tags, "
            f"task_text, task_text_ocr FROM tasks "
            f"WHERE status = 'approved' AND ({' OR '.join(conditions)})"
        )
        cursor.execute(sql, params)
    else:
        cursor.execute(
            "SELECT id, title, authors, olympiad, year, language, tags, "
            "task_text, task_text_ocr FROM tasks WHERE status = 'approved'"
        )

    rows = cursor.fetchall()
    conn.close()
    return rows


def _words(value):
    return set(re.findall(r"[\w-]+", str(value or "").casefold(), flags=re.UNICODE))


def ai_search_candidates(query, params=None, top_n=30):
    """Return a bounded SQLite lexical shortlist for GigaChat reranking."""
    params = params or {}
    terms = _words(query)
    keywords = params.get("keywords", []) if isinstance(params, dict) else []
    for keyword in keywords:
        terms.update(_words(keyword))
    terms = {term for term in terms if len(term) > 1}

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, title, authors, tags, olympiad, year, language, "
        "task_text, task_text_ocr FROM tasks WHERE status = 'approved'"
    ).fetchall()
    conn.close()

    scored = []
    for row in rows:
        task = dict(row)
        title = str(task.get("title") or "").casefold()
        metadata = " ".join(str(task.get(k) or "") for k in (
            "authors", "tags", "olympiad", "year", "language"
        )).casefold()
        body = " ".join(str(task.get(k) or "") for k in (
            "task_text", "task_text_ocr"
        )).casefold()
        score = 0.0
        for term in terms:
            if term in title:
                score += 4.0
            elif term in metadata:
                score += 2.5
            elif term in body:
                score += 1.0
        for key, weight in (("name", 5.0), ("authors", 2.5), ("tags", 2.5),
                            ("olympiad", 2.0), ("language", 1.5)):
            value = params.get(key) if isinstance(params, dict) else None
            values = value if isinstance(value, list) else [value]
            target = title if key == "name" else metadata
            for item in values:
                if item and str(item).casefold() in target:
                    score += weight
        year = params.get("year") if isinstance(params, dict) else None
        if year and str(year).isdigit() and str(task.get("year") or "") == str(year):
            score += 4.0
        if score > 0:
            task["score"] = score
            scored.append(task)

    scored.sort(key=lambda item: (-item["score"], item["id"]))
    return scored[:max(1, min(int(top_n), 100))]


def ai_search_combined(query, name=None, authors=None, tags=None, olympiad=None,
                       year=None, language=None, top_n=30):
    """Backward-compatible wrapper with no local ML/embedding inference."""
    params = {
        "name": name, "authors": authors, "tags": tags,
        "olympiad": olympiad, "year": year, "language": language,
    }
    return ai_search_candidates(query, params=params, top_n=top_n)


def get_task_texts(ids):
    if not ids:
        return {}
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    placeholders = ','.join('?' for _ in ids)
    cursor.execute(
        f"SELECT id, title, task_text, task_text_ocr FROM tasks "
        f"WHERE id IN ({placeholders})",
        ids
    )
    rows = cursor.fetchall()
    conn.close()
    return {row['id']: dict(row) for row in rows}
import asyncio
import json
import os
import re
import sqlite3

import aiohttp
import pytesseract
from aiohttp import web
from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from pdf2image import convert_from_path
from PIL import Image

from admin import admin
from create_bot import admins, bot, config, dp
from gigachat_client import GigaChatClient
from ai_search_service import AISearchService, validate_ai_search_request
from moderation import (
    add_ban, ensure_moderation_tables, is_banned, record_suspicious_query, remove_ban,
)
from db import (
    DB,
    add_task,
    init_db,
    dai_authors,
    dai_lang,
    dai_olympiads,
    dai_tags,
    task_po_id,
    top_search,
    vivod_na_check,
)

TESSERACT_CMD = config.get("TESSERACT_CMD", "")
if TESSERACT_CMD:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD

GIGACHAT = GigaChatClient(config.get("GIGACHAT_AUTH_KEY", ""))
AI_SEARCH = AISearchService(GIGACHAT)
AI_SEARCH_LAST_REQUEST = {}
AI_SEARCH_COOLDOWN_SECONDS = 15
NODUL_FOLLOW_URL = config.get("NODUL_FOLLOW_URL", "")
NODUL_UNFOLLOW_URL = config.get("NODUL_UNFOLLOW_URL", "")
API_SECRET = config.get("API_SECRET", "")

SEARCH_PARAM_LABELS = {
    "name": "Название задачи",
    "authors": "Авторы",
    "tags": "Тэги",
    "olympiad": "Олимпиада",
    "year": "Год",
    "language": "Язык",
}

LIST_CATEGORIES = [
    ("По тэгам", "list_cat:tags"),
    ("По олимпиадам", "list_cat:olympiads"),
    ("По авторам", "list_cat:authors"),
    ("По языкам", "list_cat:languages"),
]

adm = admins
step: dict = {}
answers: dict = {}
start_router = Router()

search_step: dict = {}
search_params: dict = {}
search_values: dict = {}
search_index: dict = {}
search_results: dict = {}
search_current_index: dict = {}
search_page: dict = {}

listasks_category: dict = {}
listasks_page: dict = {}
listasks_items: dict = {}
listasks_task_page: dict = {}
listasks_task_items: dict = {}


class SearchStates(StatesGroup):
    waiting_for_id = State()


class AISearchStates(StatesGroup):
    waiting_for_description = State()


class TaskSetStates(StatesGroup):
    waiting_for_requirements = State()


def clear_user_search_state(user_id: int, include_results: bool = True) -> None:
    dicts = [search_step, search_params, search_values, search_index]
    if include_results:
        dicts.append(search_results)
    for store in dicts:
        store.pop(user_id, None)


def clear_keys(mapping: dict, keys: list[str]) -> None:
    for key in keys:
        mapping.pop(key, None)


def escape_markdown_v2(text: str) -> str:
    return re.sub(r"([_*\[\]()~`>#+\-=|{}.!])", r"\\\1", text)


def make_category_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label, callback_data=data)]
            for label, data in LIST_CATEGORIES
        ]
    )


def make_params_keyboard(selected_params: list[str]) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(
                text=f"{'✅' if key in selected_params else '⬜'} {label}",
                callback_data=f"select_{key}",
            )
        ]
        for key, label in SEARCH_PARAM_LABELS.items()
    ]
    buttons.append([InlineKeyboardButton(text="Начать поиск", callback_data="start_search")])
    buttons.append([InlineKeyboardButton(text="Отмена", callback_data="cancel_search")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def make_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Отменить поиск", callback_data="cancel_search")]]
    )


def make_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Назад", callback_data="back_to_params")]]
    )


def make_single_choice_keyboard(
    items: list,
    chosen_item,
    back_callback: str,
    page: int = 0,
    items_per_page: int = 10,
) -> InlineKeyboardMarkup:
    total_pages = (len(items) + items_per_page - 1) // items_per_page
    start = page * items_per_page
    current_items = items[start : start + items_per_page]

    buttons = [
        [
            InlineKeyboardButton(
                text=f"{'✅' if item == chosen_item else '⬜'} {item}",
                callback_data=f"choose_olympiad_{idx}",
            )
        ]
        for idx, item in enumerate(current_items, start=start)
    ]

    nav_buttons = []
    if page > 0:
        nav_buttons.append(
            InlineKeyboardButton(text="Назад", callback_data=f"olympiad_page_{page - 1}")
        )
    nav_buttons.append(
        InlineKeyboardButton(
            text=f"{page + 1}/{total_pages if total_pages > 0 else 1}",
            callback_data="noop",
        )
    )
    if page < total_pages - 1:
        nav_buttons.append(
            InlineKeyboardButton(text="Вперед", callback_data=f"olympiad_page_{page + 1}")
        )
    if nav_buttons:
        buttons.append(nav_buttons)

    buttons.append(
        [
            InlineKeyboardButton(text="Готово", callback_data="done_olympiad"),
            InlineKeyboardButton(text="Пропустить", callback_data="skip_olympiad"),
            InlineKeyboardButton(text="Назад", callback_data=back_callback),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def multi_choice_keyboard(
    items: list,
    chosen_items: list,
    param_type: str,
    back_callback: str,
    page: int = 0,
    items_per_page: int = 10,
) -> InlineKeyboardMarkup:
    total_pages = (len(items) + items_per_page - 1) // items_per_page
    start = page * items_per_page
    current_items = items[start : start + items_per_page]

    buttons = [
        [
            InlineKeyboardButton(
                text=f"{'✅' if item in chosen_items else '⬜'} {item}",
                callback_data=f"choose_multi_{param_type}_{idx}",
            )
        ]
        for idx, item in enumerate(current_items, start=start)
    ]

    nav_buttons = []
    if page > 0:
        nav_buttons.append(
            InlineKeyboardButton(
                text="Назад",
                callback_data=f"multi_page_{param_type}_{page - 1}",
            )
        )
    nav_buttons.append(
        InlineKeyboardButton(
            text=f"{page + 1}/{total_pages if total_pages > 0 else 1}",
            callback_data="noop",
        )
    )
    if page < total_pages - 1:
        nav_buttons.append(
            InlineKeyboardButton(
                text="Вперед",
                callback_data=f"multi_page_{param_type}_{page + 1}",
            )
        )
    if nav_buttons:
        buttons.append(nav_buttons)

    lower_row = []
    if chosen_items:
        lower_row.append(
            InlineKeyboardButton(text="Готово", callback_data=f"done_multi_{param_type}")
        )
    lower_row.extend([
        InlineKeyboardButton(text="Пропустить", callback_data=f"skip_{param_type}"),
        InlineKeyboardButton(text="Назад", callback_data=back_callback),
    ])
    buttons.append(lower_row)
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def results_keyboard(results: list, current_index: int) -> InlineKeyboardMarkup:
    buttons = []
    if current_index > 0:
        buttons.append(InlineKeyboardButton(text="Назад", callback_data="prev_result"))
    if current_index < len(results) - 1:
        buttons.append(InlineKeyboardButton(text="Вперед", callback_data="next_result"))
    buttons.append(InlineKeyboardButton(text="Завершить поиск", callback_data="cancel_search"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def files_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Загрузить файл", callback_data="file")],
            [InlineKeyboardButton(text="Ввести текстом", callback_data="text")],
        ]
    )


def skip_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Пропустить", callback_data="skip")],
            [InlineKeyboardButton(text="Назад", callback_data="back")],
        ]
    )


def back_keyboard(buttons: list) -> InlineKeyboardMarkup:
    buttons.append([InlineKeyboardButton(text="Назад", callback_data="back")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def onlyback_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Назад", callback_data="back")]]
    )


def _paginated_tag_keyboard(
    tags_db: list,
    chosen_tags: list | None,
    page: int,
    one_page: int,
    item_prefix: str,
    page_prefix: str,
    include_skip: bool,
) -> InlineKeyboardMarkup:
    chosen = chosen_tags or []
    total = (len(tags_db) + one_page - 1) // one_page
    start = page * one_page
    tags = tags_db[start : start + one_page]

    buttons = [
        [
            InlineKeyboardButton(
                text=f"✅{tag}" if tag in chosen else tag,
                callback_data=f"{item_prefix}_{i}",
            )
        ]
        for i, tag in enumerate(tags, start=start)
    ]

    nav_row = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton(text="Назад", callback_data=f"{page_prefix}_{page - 1}")
        )
    nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{max(total, 1)}", callback_data="dlyakrasoty"))
    if page < total - 1:
        nav_row.append(
            InlineKeyboardButton(text="Вперед", callback_data=f"{page_prefix}_{page + 1}")
        )
    buttons.append(nav_row)

    lower_row = [InlineKeyboardButton(text="Готово", callback_data="done")]
    if include_skip:
        lower_row.append(InlineKeyboardButton(text="Пропустить", callback_data="skip"))
    lower_row.append(InlineKeyboardButton(text="Нет в списке", callback_data="custom_tag"))
    buttons.append(lower_row)
    return back_keyboard(buttons)


def noskip_onetag_keyboard(
    tags_db: list,
    chosen_tags,
    page: int = 0,
    one_page: int = 10,
) -> InlineKeyboardMarkup:
    return _paginated_tag_keyboard(
        tags_db=tags_db,
        chosen_tags=chosen_tags,
        page=page,
        one_page=one_page,
        item_prefix="one",
        page_prefix="ol_page",
        include_skip=False,
    )


def tags_keyboard(
    tags_db: list,
    chosen_tags,
    page: int = 0,
    one_page: int = 10,
) -> InlineKeyboardMarkup:
    return _paginated_tag_keyboard(
        tags_db=tags_db,
        chosen_tags=chosen_tags,
        page=page,
        one_page=one_page,
        item_prefix="tag",
        page_prefix="page",
        include_skip=True,
    )


def make_pagination_keyboard(
    items: list,
    page: int,
    prefix: str,
    per_page: int = 10,
) -> InlineKeyboardMarkup:
    start = page * per_page
    end = start + per_page
    current_items = items[start:end]

    inline_keyboard = []
    for idx, item in enumerate(current_items, start=start):
        if isinstance(item, dict):
            callback_data = f"show_task_id:{item['id']}"
            text = item["text"]
        else:
            callback_data = f"list_click:{prefix}:{idx}"
            text = str(item)
        inline_keyboard.append([InlineKeyboardButton(text=text, callback_data=callback_data)])

    nav_row = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton(text="Назад", callback_data=f"list_nav:{prefix}:{page - 1}")
        )
    total_pages = (len(items) + per_page - 1) // per_page
    if total_pages > 1:
        nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if end < len(items):
        nav_row.append(
            InlineKeyboardButton(text="Вперед", callback_data=f"list_nav:{prefix}:{page + 1}")
        )
    if nav_row:
        inline_keyboard.append(nav_row)

    if prefix != "menu":
        inline_keyboard.append(
            [InlineKeyboardButton(text="⬅Назад к категориям", callback_data="list_back_to_menu")]
        )
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)


async def set_commands(bot) -> None:
    await bot.set_my_commands([
        BotCommand(command="start", description="Начать работу"),
        BotCommand(command="search", description="Поиск по базе данных"),
        BotCommand(command="aisearch", description="Умный поиск одной задачи"),
        BotCommand(command="taskset", description="Подбор набора задач"),
        BotCommand(command="aisearch_ban", description="Ограничить AI-поиск для пользователя"),
        BotCommand(command="aisearch_unban", description="Снять ограничение AI-поиска"),
        BotCommand(command="add", description="Предложить новую задачу"),
        BotCommand(command="pending", description="Задачи на одобрении"),
        BotCommand(command="listasks", description="Просмотр задач по параметрам"),
        BotCommand(command="moderate", description="Сменить статус задачи"),
        BotCommand(command="backup", description="Сохранить текущую версию базы данных"),
        BotCommand(command="get", description="Достать любую задачу по ее id"),
        BotCommand(command="follow", description="Подписаться на рассылку задач"),
        BotCommand(command="unfollow", description="Отписаться от рассылки задач"),
    ])


async def health(request):
    return web.Response(text="ok")


def _safe_error_marker(exc: Exception) -> str:
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return f"{type(exc).__name__} HTTP {status_code}"
    return type(exc).__name__


async def _notify_suspicious(user_id: int, query: str, reason: str) -> None:
    record_suspicious_query(user_id, query, reason)
    notification = (
        "Подозрительный запрос AI-поиска\n"
        f"Telegram ID: {user_id}\n"
        f"Категория: {reason or 'не указана'}\n"
        f"Фрагмент: {(query or '')[:300]}"
    )
    for admin_id in adm:
        try:
            await bot.send_message(chat_id=admin_id, text=notification, parse_mode=None)
        except Exception as exc:
            print(f"Suspicious-query notification failed: {type(exc).__name__}")


async def ai_search(request):
    try:
        data = await request.json()
    except (json.JSONDecodeError, ValueError, aiohttp.ContentTypeError, UnicodeDecodeError):
        return web.json_response({"error": "bad request"}, status=400)
    try:
        query, user_id = validate_ai_search_request(data)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    if is_banned(user_id):
        return web.json_response({"error": "AI search is unavailable"}, status=403)

    try:
        result = await AI_SEARCH.search(query)
    except Exception as exc:
        print(f"HTTP AI search failed: {_safe_error_marker(exc)}")
        return web.json_response({"error": "search temporarily unavailable"}, status=503)
    if result.get("suspicious"):
        await _notify_suspicious(user_id, query, result.get("reason", ""))
    return web.json_response(result)


async def random_task(request):
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, title, task_text, task_file_id, language "
        "FROM tasks "
        "WHERE status = 'approved' ORDER BY RANDOM() LIMIT 1"
    )
    row = cursor.fetchone()
    conn.close()

    if not row:
        return web.json_response({"error": "no tasks"}, status=404)

    text = row["task_text"] or None

    return web.json_response({
        "id": row["id"],
        "title": row["title"],
        "text": text,
        "file_id": row["task_file_id"] if not text else None,
        "language": row["language"],
    })


@web.middleware
async def api_key_middleware(request, handler):
    if request.path != "/":
        if not API_SECRET:
            return web.json_response({"error": "server API key is not configured"}, status=503)
        import hmac
        supplied = request.headers.get("X-Api-Key", "")
        if not hmac.compare_digest(supplied, API_SECRET):
            return web.json_response({"error": "forbidden"}, status=403)
    return await handler(request)


async def start_web() -> web.AppRunner:
    app = web.Application(middlewares=[api_key_middleware])
    app.router.add_get("/", health)
    app.router.add_post("/ai_search", ai_search)
    app.router.add_get("/random_task", random_task)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 10000)))
    await site.start()
    return runner


def _get_multi_items(param_type: str) -> list:
    if param_type == "authors":
        return dai_authors()
    if param_type == "tags":
        return dai_tags()
    return dai_lang()


def _search_back_callback(user_id: int) -> str:
    return "back_to_params" if search_index.get(user_id, 0) == 0 else "back_to_previous"


async def next_param(message: Message, user_id: int) -> None:
    params_list = search_params[user_id]
    current_index = search_index[user_id]

    if current_index >= len(params_list):
        state = dp.fsm.resolve_context(bot, message.chat.id, user_id)
        await perform_search(message, user_id, state)
        return

    current_param = params_list[current_index]
    back_callback = _search_back_callback(user_id)

    if current_param == "olympiad":
        items = dai_olympiads()
        chosen = search_values[user_id].get(current_param)
        search_step[user_id] = f"selecting_{current_param}"
        current_page = search_page.get(f"olympiad_{user_id}", 0)
        await message.answer(
            f"Вопрос {current_index + 1} из {len(params_list)}\n\n"
            "Ты выбрал параметр: олимпиада\n\n"
            "Выбери олимпиаду из списка (можно только одну):",
            reply_markup=make_single_choice_keyboard(items, chosen, back_callback, current_page),
        )
        return

    if current_param in {"authors", "tags", "language"}:
        titles = {"authors": "авторы", "tags": "тэги", "language": "язык"}
        items = _get_multi_items(current_param)
        chosen = search_values[user_id].get(current_param, [])
        search_step[user_id] = f"selecting_{current_param}"
        current_page = search_page.get(f"{current_param}_{user_id}", 0)
        await message.answer(
            f"Вопрос {current_index + 1} из {len(params_list)}\n\n"
            f"Ты выбрал параметр: {titles[current_param]}\n\n"
            "Выбери нужное (можно несколько):",
            reply_markup=multi_choice_keyboard(
                items, chosen, current_param, back_callback, current_page
            ),
        )
        return

    param_info = {
        "name": ("название задачи", "Введи название задачи (можно часть слова)"),
        "year": ("год", "Введи год (например: 2024)"),
    }
    param_name, prompt_text = param_info.get(current_param, (current_param, "Введи значение"))

    search_step[user_id] = f"asking_{current_param}"
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Пропустить", callback_data=f"skip_{current_param}")],
            [InlineKeyboardButton(text="Назад", callback_data=back_callback)],
        ]
    )
    await message.answer(
        f"Вопрос {current_index + 1} из {len(params_list)}\n\n"
        f"Ты выбрал параметр: {param_name}\n\n"
        f"{prompt_text}",
        reply_markup=keyboard,
    )


async def handle_search_input(message: Message) -> None:
    user_id = message.from_user.id
    current_step = search_step.get(user_id)
    if not current_step or not current_step.startswith("asking_"):
        return

    current_param = current_step.replace("asking_", "")
    raw_value = (message.text or "").strip()
    if not raw_value:
        await message.answer("Пожалуйста, введи значение.", reply_markup=make_back_keyboard())
        return

    if current_param in {"authors", "tags", "language"}:
        value_list = [item.strip() for item in raw_value.split(",") if item.strip()]
    elif current_param == "year":
        try:
            year = int(raw_value)
        except ValueError:
            await message.answer(
                "Пожалуйста, введи год числом (например: 2024).",
                reply_markup=make_back_keyboard(),
            )
            return
        if not 1800 <= year <= 2030:
            await message.answer(
                "Год должен быть в диапазоне от 1800 до 2030. Попробуй ещё раз.",
                reply_markup=make_back_keyboard(),
            )
            return
        value_list = [year]
    else:
        value_list = [raw_value]

    search_values[user_id][current_param] = value_list
    search_index[user_id] += 1
    await next_param(message, user_id)


async def perform_search(message: Message, user_id: int, state: FSMContext) -> None:
    values_dict = search_values[user_id]
    all_params = {
        "name": None,
        "authors": None,
        "tags": None,
        "olympiad": None,
        "year": None,
        "language": None,
    }
    for param, value in values_dict.items():
        all_params[param] = [value] if param == "olympiad" and value else value

    status_message = await message.answer("Ищу задачи в базе данных... Подожди немного.")
    try:
        results = top_search(
            all_params["name"],
            all_params["authors"],
            all_params["tags"],
            all_params["olympiad"],
            all_params["year"],
            all_params["language"],
        )
        await status_message.delete()

        if not results:
            await message.answer(
                "Задачи не найдены\n\n"
                "Попробуй выбрать другие параметры или использовать /search для нового поиска"
            )
            return

        lines = [f"Найдено задач: {len(results)}\n"]
        for i, task in enumerate(results[:5], 1):
            title = task.get("title") or "Без названия"
            lines.append(f"{i}. {title} (id: {task.get('id', '')})")
            if task.get("authors"):
                authors = task["authors"]
                authors_str = ", ".join(authors) if isinstance(authors, list) else authors
                lines.append(f"Авторы: {authors_str}")
            if task.get("olympiad"):
                year_part = f" ({task['year']})" if task.get("year") else ""
                lines.append(f"Олимпиада: {task['olympiad']}{year_part}")
            if task.get("language"):
                langs = task["language"]
                langs_str = ", ".join(langs) if isinstance(langs, list) else langs
                lines.append(f"Язык: {langs_str}")
            if task.get("tags"):
                tags = task["tags"]
                tags_str = ", ".join(tags[:5]) if isinstance(tags, list) else tags
                lines.append(f"Тэги: {tags_str}")
            lines.append("")

        await message.answer("\n".join(lines).strip())
        await message.answer(
            "Введи <b>ID задачи</b> с клавиатуры, чтобы получить её условие и ответ:",
            parse_mode="HTML",
        )
        await state.set_state(SearchStates.waiting_for_id)

        search_results[user_id] = results
        search_step[user_id] = "waiting_for_id"
        clear_user_search_state(user_id, include_results=False)
    except Exception as e:
        await status_message.delete()
        await message.answer(f"Ошибка при поиске: {e}")
        clear_user_search_state(user_id, include_results=True)


async def handle_search_callbacks(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    data = callback.data

    if user_id not in search_step:
        await callback.answer("Сначала введи /search")
        return

    if data == "back_to_params":
        search_step[user_id] = "choosing_params"
        await callback.message.edit_reply_markup(None)
        await callback.message.answer(
            "Выбери параметры для поиска:",
            reply_markup=make_params_keyboard(search_params[user_id]),
        )
        await callback.answer()
        return

    if data == "back_to_previous":
        search_index[user_id] -= 1
        prev_param = search_params[user_id][search_index[user_id]]
        search_values[user_id].pop(prev_param, None)
        await callback.message.edit_reply_markup(None)
        await next_param(callback.message, user_id)
        await callback.answer()
        return

    if data == "cancel_search":
        clear_user_search_state(user_id, include_results=False)
        await callback.message.edit_reply_markup(None)
        await callback.message.answer("Поиск отменён. Используй /search для нового поиска.")
        await callback.answer()
        return

    if data.startswith("select_"):
        param = data.replace("select_", "")
        if param in search_params[user_id]:
            search_params[user_id].remove(param)
            await callback.answer(f"Убран параметр: {param}")
        else:
            search_params[user_id].append(param)
            await callback.answer(f"Добавлен параметр: {param}")
        await callback.message.edit_reply_markup(
            reply_markup=make_params_keyboard(search_params[user_id])
        )
        return

    if data.startswith("olympiad_page_"):
        new_page = int(data.split("_")[-1])
        search_page[f"olympiad_{user_id}"] = new_page
        items = dai_olympiads()
        chosen = search_values[user_id].get("olympiad")
        await callback.message.edit_reply_markup(
            reply_markup=make_single_choice_keyboard(
                items, chosen, _search_back_callback(user_id), new_page
            )
        )
        await callback.answer()
        return

    if data.startswith("choose_olympiad_"):
        idx = int(data.split("_")[2])
        items = dai_olympiads()
        if idx < len(items):
            value = items[idx]
            search_values[user_id]["olympiad"] = value
            await callback.answer(f"Выбрана олимпиада: {value}")
            current_page = search_page.get(f"olympiad_{user_id}", 0)
            await callback.message.edit_reply_markup(
                reply_markup=make_single_choice_keyboard(
                    items, value, _search_back_callback(user_id), current_page
                )
            )
        return

    if data == "done_olympiad":
        if "olympiad" not in search_values[user_id]:
            await callback.answer("Пожалуйста, выбери олимпиаду или нажми «Пропустить»!")
            return
        search_page.pop(f"olympiad_{user_id}", None)
        search_index[user_id] += 1
        await callback.message.edit_reply_markup(None)
        await next_param(callback.message, user_id)
        await callback.answer()
        return

    if data.startswith("multi_page_"):
        parts = data.split("_")
        if len(parts) >= 4:
            param_type, new_page = parts[2], int(parts[3])
            search_page[f"{param_type}_{user_id}"] = new_page
            items = _get_multi_items(param_type)
            chosen = search_values[user_id].get(param_type, [])
            await callback.message.edit_reply_markup(
                reply_markup=multi_choice_keyboard(
                    items, chosen, param_type, _search_back_callback(user_id), new_page
                )
            )
        await callback.answer()
        return

    if data.startswith("choose_multi_"):
        parts = data.split("_")
        if len(parts) >= 4:
            param_type, idx = parts[2], int(parts[3])
            items = _get_multi_items(param_type)
            if idx < len(items):
                value = items[idx]
                selected = search_values[user_id].setdefault(param_type, [])
                if value in selected:
                    selected.remove(value)
                    await callback.answer(f"Убран {param_type}: {value}")
                else:
                    selected.append(value)
                    await callback.answer(f"Добавлен {param_type}: {value}")
            current_page = search_page.get(f"{param_type}_{user_id}", 0)
            await callback.message.edit_reply_markup(
                reply_markup=multi_choice_keyboard(
                    items,
                    search_values[user_id][param_type],
                    param_type,
                    _search_back_callback(user_id),
                    current_page,
                )
            )
        return

    if data.startswith("done_multi_"):
        param_type = data.replace("done_multi_", "")
        search_values[user_id].setdefault(param_type, [])
        search_page.pop(f"{param_type}_{user_id}", None)
        search_index[user_id] += 1
        await callback.message.edit_reply_markup(None)
        await next_param(callback.message, user_id)
        await callback.answer()
        return

    if data.startswith("skip_"):
        param_type = data.replace("skip_", "")
        search_values[user_id][param_type] = [] if param_type in {"authors", "tags", "language"} else None
        if param_type in {"olympiad", "authors", "tags", "language"}:
            search_page.pop(f"{param_type}_{user_id}", None)
        search_index[user_id] += 1
        await callback.message.edit_reply_markup(None)
        await next_param(callback.message, user_id)
        await callback.answer()
        return

    if data == "start_search":
        if not search_params[user_id]:
            await callback.answer("Выбери хотя бы один параметр!")
            return
        keys = [k for k in search_page if k.endswith(f"_{user_id}")]
        clear_keys(search_page, keys)
        search_values[user_id] = {}
        search_index[user_id] = 0
        await callback.message.edit_reply_markup(None)
        await next_param(callback.message, user_id)
        await callback.answer()


async def full_task(message: Message, task: dict) -> None:
    task_id = task.get("id", "")
    title = task.get("title") or "Без названия"

    lines = [f"{title} (id: {task_id})\n"]
    if task.get("authors"):
        lines.append(f"Авторы: {task['authors']}")
    if task.get("olympiad"):
        lines.append(f"Олимпиада: {task['olympiad']} ({task['year'] or '—'})")
    if task.get("language"):
        lines.append(f"Язык: {task['language']}")
    if task.get("tags"):
        lines.append(f"Тэги: {task['tags']}")

    await message.answer("\n".join(lines).strip())
    await message.answer("Условие задачи:")
    if task.get("task_text"):
        await message.answer(task["task_text"])
    if task.get("task_file_id"):
        await message.answer_document(document=task["task_file_id"], caption="Файл задачи")

    await message.answer("Ответ на задачу:")
    if task.get("answer_text"):
        safe_answer = escape_markdown_v2(task["answer_text"])
        await message.answer(f"||{safe_answer}||", parse_mode="MarkdownV2")
    if task.get("answer_file_id"):
        await message.answer_document(document=task["answer_file_id"], caption="Файл ответа")


async def _open_tag_step(
    message: Message,
    user_id: int,
    fetcher,
    field: str,
    custom_field: str,
    default_value,
    next_step,
    step_value: float,
    prompt: str,
    single_choice: bool = False,
) -> None:
    tags_db = fetcher()
    user_answers = answers.setdefault(user_id, {})
    if field not in user_answers or user_answers[field] is None:
        user_answers[field] = list(default_value) if isinstance(default_value, list) else default_value
    user_answers.setdefault(custom_field, [] if isinstance(default_value, list) else None)
    user_answers["tags_db"] = tags_db
    user_answers["info"] = field
    user_answers["custom"] = custom_field
    user_answers["next"] = next_step

    step[user_id] = step_value
    keyboard = (
        noskip_onetag_keyboard(tags_db, user_answers[field])
        if single_choice
        else tags_keyboard(tags_db, user_answers[field])
    )
    await message.answer(prompt, reply_markup=keyboard)


async def get_tags1(message: Message, user_id: int) -> None:
    await _open_tag_step(
        message,
        user_id,
        dai_authors,
        "authors",
        "custom_authors",
        [],
        2,
        1.1,
        'Шаг 1. Выбери авторов задачи из списка. Если не хочешь указывать, нажми "Пропустить".',
    )


async def get_tags3(message: Message, user_id: int) -> None:
    await _open_tag_step(
        message,
        user_id,
        dai_olympiads,
        "olympiad",
        "custom_olympiad",
        None,
        4,
        3.1,
        "Шаг 3. Выбери олимпиаду, на которой встретилась задача, из списка. "
        "Этот шаг обязателен, так как ты указал год.",
        single_choice=True,
    )


async def get_tags4(message: Message, user_id: int) -> None:
    await _open_tag_step(
        message,
        user_id,
        dai_lang,
        "language",
        "custom_language",
        [],
        5,
        4.1,
        'Шаг 4. Выбери из списка язык, которому посвящена задача. Если не хочешь указывать, нажми "Пропустить".',
    )


async def get_tags5(message: Message, user_id: int) -> None:
    await _open_tag_step(
        message,
        user_id,
        dai_tags,
        "tags",
        "customs",
        [],
        6.1,
        5.1,
        'Шаг 5. Выбери тэги, связанные с задачей. Если не хочешь указывать, нажми "Пропустить".',
    )


async def _advance_after_tag_step(message: Message, user_id: int, next_step) -> None:
    if next_step == 2:
        await message.answer(
            'Шаг 2. Добавь год олимпиады. Если не помнишь, нажми "Пропустить", '
            "однако тогда ты пропустишь также Шаг 3 с указанием олимпиады.",
            reply_markup=skip_keyboard(),
        )
    elif next_step == 4:
        await get_tags4(message, user_id)
    elif next_step == 5:
        await get_tags5(message, user_id)
    elif next_step == 6.1:
        await message.answer("Шаг 6. Как ты хочешь добавить задачу?", reply_markup=files_keyboard())


async def handle_tags(callback: CallbackQuery, user_id: int) -> None:
    data = callback.data
    user_answers = answers[user_id]
    info = user_answers.get("info")
    custom = user_answers.get("custom")
    next_step = user_answers.get("next")
    tags_db = user_answers.get("tags_db", [])

    if not info:
        return

    if data.startswith("page_"):
        page = int(data.split("_")[-1])
        user_answers["page"] = page
        await callback.message.edit_reply_markup(
            reply_markup=tags_keyboard(tags_db, user_answers[info], page)
        )
        await callback.answer()
        return

    if data.startswith("ol_page_"):
        page = int(data.split("_")[-1])
        user_answers["page"] = page
        await callback.message.edit_reply_markup(
            reply_markup=noskip_onetag_keyboard(tags_db, user_answers["olympiad"], page)
        )
        await callback.answer()
        return

    if step.get(user_id) == 3.1:
        if data.startswith("one_"):
            ind = int(data[4:])
            if ind >= len(tags_db):
                return
            tag = tags_db[ind]
            user_answers["olympiad"] = tag
            await callback.message.edit_reply_markup(
                reply_markup=noskip_onetag_keyboard(tags_db, tag)
            )
            await callback.answer(f'Ты выбрал олимпиаду "{tag}".')
        elif data == "custom_tag":
            step[user_id] = 3.2
            await callback.message.edit_reply_markup(None)
            await callback.message.answer("Введи название олимпиады.", reply_markup=onlyback_keyboard())
            await callback.answer()
        elif data == "done":
            chosen_olympiad = user_answers.get("olympiad") or user_answers.get("custom_olympiad")
            if not chosen_olympiad:
                await callback.answer('Пожалуйста, выбери олимпиаду или нажми "Нет в списке".')
                return
            user_answers["olympiad"] = chosen_olympiad
            clear_keys(user_answers, ["custom_olympiad", "tags_db", "info", "custom", "next"])
            step[user_id] = 4
            await callback.message.edit_reply_markup(None)
            await get_tags4(callback.message, user_id)
            await callback.answer()
        return

    if data.startswith("tag_"):
        ind = int(data[4:])
        if ind >= len(tags_db):
            return
        tag = tags_db[ind]
        if tag in user_answers[info]:
            user_answers[info].remove(tag)
            await callback.answer(f'Тэг "{tag}" удалён.')
        else:
            user_answers[info].append(tag)
            await callback.answer(f'Тэг "{tag}" добавлен.')
        await callback.message.edit_reply_markup(
            reply_markup=tags_keyboard(tags_db, user_answers[info])
        )
    elif data == "custom_tag":
        step[user_id] = round(step[user_id] + 0.1, 1)
        await callback.message.edit_reply_markup(None)
        await callback.message.answer(
            f'Введи свои варианты для "{info}" через запятую, если их несколько.',
            reply_markup=onlyback_keyboard(),
        )
        await callback.answer()
    elif data == "done":
        merged = list(set((user_answers.get(custom) or []) + (user_answers.get(info) or [])))
        user_answers[info] = merged
        if not merged:
            await callback.answer('Выбери хотя бы один тэг или нажми "Пропустить".')
            return
        clear_keys(user_answers, [custom, "tags_db", "info", "custom", "next"])
        step[user_id] = next_step
        await callback.message.edit_reply_markup(None)
        await callback.message.answer(f"Выбранные тэги: {', '.join(merged)}")
        await _advance_after_tag_step(callback.message, user_id, next_step)
        await callback.answer()
    elif data == "skip":
        user_answers[info] = []
        clear_keys(user_answers, [custom, "tags_db", "info", "custom", "next"])
        step[user_id] = next_step
        await callback.message.edit_reply_markup(None)
        await _advance_after_tag_step(callback.message, user_id, next_step)
        await callback.answer()


@start_router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Привет! Это база лингвистических задач, в которой ты можешь найти задания "
        "по автору, олимпиаде, году и т. п. Пиши /add, чтобы добавить задачу, "
        "или /search, чтобы найти задачу."
    )


@start_router.message(Command("search"))
async def cmd_search(message: Message, state: FSMContext) -> None:
    await state.clear()
    user_id = message.from_user.id
    search_step[user_id] = "choosing_params"
    search_params[user_id] = []
    search_values[user_id] = {}
    search_index[user_id] = 0

    await message.answer(
        "Поиск задачи\n\n"
        "Выбери параметры, которые ты помнишь о задаче.\n"
        "Можно выбрать несколько. Нажми на параметр, чтобы добавить или убрать его.\n\n"
        "Когда выберешь всё, что помнишь, нажми «Начать поиск».",
        reply_markup=make_params_keyboard([]),
    )


@start_router.message(Command("add"))
async def cmd_add(message: Message, state: FSMContext) -> None:
    await state.clear()
    user_id = message.from_user.id
    clear_user_search_state(user_id, include_results=True)
    step[user_id] = 0
    await message.answer(
        'Шаг 0. Введи название задачи. Если не хочешь указывать, нажми "Пропустить".',
        reply_markup=skip_keyboard(),
    )


@start_router.message(Command("get"))
async def cmd_get(message: Message, state: FSMContext) -> None:
    await message.answer(
        "Введи <b>ID задачи</b>, чтобы получить её условие и ответ:",
        parse_mode="HTML",
    )
    await state.set_state(SearchStates.waiting_for_id)


@start_router.message(Command("aisearch"))
async def cmd_aisearch(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "Пришли описание одной задачи: тему, слова из условия, язык, олимпиаду, год "
        "или любые другие детали, которые помнишь.",
        parse_mode=None,
    )
    await state.set_state(AISearchStates.waiting_for_description)


@start_router.message(AISearchStates.waiting_for_description)
async def handle_aisearch_description(message: Message, state: FSMContext) -> None:
    query = (message.text or "").strip()
    await state.clear()
    if not query:
        await message.answer("Пришли текстовое описание задачи.", parse_mode=None)
        return
    if len(query) > 4000:
        await message.answer("Описание слишком длинное. Сократи его до 4000 символов.", parse_mode=None)
        return
    user_id = message.from_user.id
    if is_banned(user_id):
        await message.answer("Умный поиск для этого пользователя недоступен.", parse_mode=None)
        return
    now = asyncio.get_running_loop().time()
    remaining = AI_SEARCH_COOLDOWN_SECONDS - (now - AI_SEARCH_LAST_REQUEST.get(user_id, 0.0))
    if remaining > 0:
        await message.answer(f"Подожди ещё {int(remaining) + 1} сек. перед следующим поиском.", parse_mode=None)
        return
    AI_SEARCH_LAST_REQUEST[user_id] = now
    try:
        result = await AI_SEARCH.search(query)
        if result.get("suspicious"):
            await _notify_suspicious(user_id, query, result.get("reason", ""))
        await message.answer(result["text"], parse_mode=None)
    except Exception as exc:
        print(f"Telegram AI search failed: {_safe_error_marker(exc)}")
        await message.answer("Поиск временно недоступен. Попробуй ещё раз позже.", parse_mode=None)


@start_router.message(Command("taskset"))
async def cmd_taskset(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "Опиши, какие задачи нужны для набора. Например: две на одушевлённость, "
        "две на дефектные парадигмы и две на морфологию прилагательных.",
        parse_mode=None,
    )
    await state.set_state(TaskSetStates.waiting_for_requirements)


@start_router.message(TaskSetStates.waiting_for_requirements)
async def handle_taskset_request(message: Message, state: FSMContext) -> None:
    query = (message.text or "").strip()
    await state.clear()
    if not query:
        await message.answer("Пришли описание желаемого набора задач.", parse_mode=None)
        return
    if len(query) > 4000:
        await message.answer("Описание слишком длинное. Сократи его до 4000 символов.", parse_mode=None)
        return
    user_id = message.from_user.id
    if is_banned(user_id):
        await message.answer("Подбор набора для этого пользователя недоступен.", parse_mode=None)
        return
    now = asyncio.get_running_loop().time()
    remaining = AI_SEARCH_COOLDOWN_SECONDS - (now - AI_SEARCH_LAST_REQUEST.get(user_id, 0.0))
    if remaining > 0:
        await message.answer(f"Подожди ещё {int(remaining) + 1} сек. перед следующим запросом.", parse_mode=None)
        return
    AI_SEARCH_LAST_REQUEST[user_id] = now
    try:
        result = await AI_SEARCH.build_task_set(query)
        if result.get("suspicious"):
            await _notify_suspicious(user_id, query, result.get("reason", ""))
        await message.answer(result["text"], parse_mode=None)
    except Exception as exc:
        print(f"Telegram task-set search failed: {_safe_error_marker(exc)}")
        await message.answer("Подбор временно недоступен. Попробуй ещё раз позже.", parse_mode=None)


@start_router.message(Command("aisearch_ban"))
async def cmd_aisearch_ban(message: Message) -> None:
    if message.from_user.id not in adm:
        await message.answer("У вас нет прав для этого действия.", parse_mode=None)
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        await message.answer("Формат: /aisearch_ban TELEGRAM_ID [причина]", parse_mode=None)
        return
    changed = add_ban(int(parts[1]), parts[2] if len(parts) > 2 else "", message.from_user.id)
    await message.answer("Ограничение добавлено." if changed else "Пользователь уже ограничен.", parse_mode=None)


@start_router.message(Command("aisearch_unban"))
async def cmd_aisearch_unban(message: Message) -> None:
    if message.from_user.id not in adm:
        await message.answer("У вас нет прав для этого действия.", parse_mode=None)
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        await message.answer("Формат: /aisearch_unban TELEGRAM_ID", parse_mode=None)
        return
    changed = remove_ban(int(parts[1]))
    await message.answer("Ограничение снято." if changed else "Пользователь не найден в списке.", parse_mode=None)


@start_router.message(Command("follow"))
async def cmd_follow(message: Message) -> None:
    if NODUL_FOLLOW_URL.startswith("http"):
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    NODUL_FOLLOW_URL,
                    json={"user_id": message.from_user.id, "chat_id": message.chat.id},
                ):
                    pass
        except Exception as e:
            print(f"Nodul follow error: {e}")
    await message.answer("Ты подписался на еженедельную рассылку задач! 🎉")


@start_router.message(Command("unfollow"))
async def cmd_unfollow(message: Message) -> None:
    if NODUL_UNFOLLOW_URL.startswith("http"):
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    NODUL_UNFOLLOW_URL,
                    json={"user_id": message.from_user.id, "chat_id": message.chat.id},
                ):
                    pass
        except Exception as e:
            print(f"Nodul unfollow error: {e}")
    await message.answer("Ты отписался от еженедельной рассылки задач((")


@start_router.message(Command("backup"))
async def backup(message: Message) -> None:
    if message.from_user.id not in adm:
        await message.answer("У вас нет прав для этого действия.")
        return
    await message.answer_document(FSInputFile(DB), caption="Бэкап БД")


@start_router.message(SearchStates.waiting_for_id)
async def process_task_id_input(message: Message, state: FSMContext) -> None:
    user_id = message.from_user.id
    if not message.text or not message.text.isdigit():
        await message.answer("Пожалуйста, введи корректный числовой ID задачи.")
        return

    task_id = int(message.text)
    task = task_po_id(task_id)
    if not task:
        await message.answer("Задача с таким ID не найдена в нашей базе данных. Попробуй ещё раз:")
        return

    await state.clear()
    clear_user_search_state(user_id, include_results=True)

    task_data, answer_data = task[0], task[1]
    await message.answer(f"<b>Содержимое задачи (id: {task_id})</b>", parse_mode="HTML")

    if not task_data:
        await message.answer("<b>Условие задачи:</b> отсутствует", parse_mode="HTML")
    elif isinstance(task_data, str) and len(task_data) > 30 and not task_data.startswith("http") and " " not in task_data:
        await message.answer_document(document=task_data, caption="Файл с условием задачи:")
    else:
        await message.answer(f"<b>Условие задачи:</b>\n{task_data}", parse_mode="HTML")

    if not answer_data:
        await message.answer("<b>Ответ на задачу:</b> Сам думай, дурачина!", parse_mode="HTML")
    elif isinstance(answer_data, str) and len(answer_data) > 30 and not answer_data.startswith("http") and " " not in answer_data:
        await message.answer_document(document=answer_data, caption="Файл с ответом на задачу:")
    else:
        await message.answer(
            "<b>Ответ на задачу (нажми, чтобы посмотреть):</b>\n"
            f"<tg-spoiler>{answer_data}</tg-spoiler>",
            parse_mode="HTML",
        )

    await message.answer("Для нового поиска введи /search")


@start_router.message(Command("listasks"))
async def cmd_listasks(message: Message) -> None:
    await message.answer(
        "Выбери категорию для просмотра задач:",
        reply_markup=make_category_keyboard(),
    )


@start_router.callback_query(F.data.startswith("list_cat:"))
async def process_list_category(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    category = callback.data.split(":")[1]
    listasks_category[user_id] = category
    listasks_page[user_id] = 0

    category_map = {
        "tags": (dai_tags, "Доступные тэги:"),
        "olympiads": (dai_olympiads, "Доступные олимпиады:"),
        "authors": (dai_authors, "Доступные авторы:"),
        "languages": (dai_lang, "Доступные языки:"),
    }
    fetcher, title_text = category_map[category]
    cleaned_items = fetcher()
    if not cleaned_items:
        await callback.answer("В этой категории пока нет элементов.", show_alert=True)
        return

    listasks_items[user_id] = cleaned_items
    await callback.message.edit_text(
        title_text,
        reply_markup=make_pagination_keyboard(cleaned_items, page=0, prefix="item"),
    )
    await callback.answer()


@start_router.callback_query(F.data.startswith("list_nav:item:"))
async def process_item_navigation(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    page = int(callback.data.split(":")[2])
    listasks_page[user_id] = page
    await callback.message.edit_reply_markup(
        reply_markup=make_pagination_keyboard(listasks_items.get(user_id, []), page=page, prefix="item")
    )
    await callback.answer()


@start_router.callback_query(F.data.startswith("list_click:item:"))
async def process_item_click(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    item_index = int(callback.data.split(":")[2])
    items = listasks_items.get(user_id, [])
    if item_index >= len(items):
        await callback.answer("Ошибка сессии. Введите /listasks заново.", show_alert=True)
        return

    selected_value = items[item_index]
    col_map = {
        "tags": "tags",
        "olympiads": "olympiad",
        "authors": "authors",
        "languages": "language",
    }
    column = col_map.get(listasks_category.get(user_id), "tags")

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(
        f"SELECT id, title, olympiad, year FROM tasks WHERE {column} LIKE ? AND status = 'approved'",
        (f"%{selected_value}%",),
    )
    db_tasks = cursor.fetchall()
    conn.close()

    task_buttons_data = [
        {
            "id": t["id"],
            "text": (
                t["title"].strip()
                if t["title"] and t["title"].strip()
                else f"Олимпиада: {t['olympiad'] or 'Олимпиада'} ({t['year'] or '---'})"
            ),
        }
        for t in db_tasks
    ]
    listasks_task_items[user_id] = task_buttons_data
    listasks_task_page[user_id] = 0

    await callback.message.edit_text(
        f"Задачи по запросу «{selected_value}»:",
        reply_markup=make_pagination_keyboard(task_buttons_data, page=0, prefix="task"),
    )
    await callback.answer()


@start_router.callback_query(F.data.startswith("list_nav:task:"))
async def process_task_navigation(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    page = int(callback.data.split(":")[2])
    listasks_task_page[user_id] = page
    await callback.message.edit_reply_markup(
        reply_markup=make_pagination_keyboard(
            listasks_task_items.get(user_id, []), page=page, prefix="task"
        )
    )
    await callback.answer()


@start_router.callback_query(F.data == "list_back_to_menu")
async def process_back_to_menu(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "Выбери категорию для просмотра задач:",
        reply_markup=make_category_keyboard(),
    )
    await callback.answer()


@start_router.callback_query(F.data == "noop")
async def process_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@start_router.callback_query(F.data.startswith("show_task_id:"))
async def process_show_task_callback(callback: CallbackQuery) -> None:
    task_id = int(callback.data.split(":")[1])
    task = vivod_na_check(task_id)
    if not task:
        await callback.answer("Ошибка: Задача не найдена.", show_alert=True)
        return
    await callback.message.delete()
    await full_task(callback.message, task)
    await callback.answer()


@start_router.callback_query()
async def callbacks(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    data = callback.data

    if user_id in search_step:
        await handle_search_callbacks(callback)
        return

    current_step = step.get(user_id)
    user_answers = answers.setdefault(user_id, {})

    if data == "back":
        if current_step is None:
            await callback.answer()
            return
        await callback.message.edit_reply_markup(None)
        if current_step == 0:
            step.pop(user_id, None)
            answers.pop(user_id, None)
            await callback.message.answer(
                "Ты вернулся в главное меню. Пиши /add, чтобы добавить задачу, или /search, чтобы найти задачу."
            )
        elif current_step in (1, 1.1):
            clear_keys(user_answers, ["authors", "custom_authors"])
            step[user_id] = 0
            await callback.message.answer(
                'Шаг 0. Введи название задачи. Если не хочешь указывать, нажми "Пропустить".',
                reply_markup=skip_keyboard(),
            )
        elif current_step == 2:
            user_answers.pop("year", None)
            await get_tags1(callback.message, user_id)
        elif current_step in (3, 3.1, 3.2):
            clear_keys(user_answers, ["olympiad", "custom_olympiad"])
            step[user_id] = 2
            await callback.message.answer(
                'Шаг 2. Добавь год олимпиады. Если не помнишь, нажми "Пропустить", '
                "однако тогда ты пропустишь также Шаг 3 с указанием олимпиады.",
                reply_markup=skip_keyboard(),
            )
        elif current_step in (4, 4.1, 4.2):
            clear_keys(user_answers, ["language", "custom_language"])
            if user_answers.get("year") is None:
                step[user_id] = 2
                await callback.message.answer(
                    'Шаг 2. Добавь год олимпиады. Если не помнишь, нажми "Пропустить", '
                    "однако тогда ты пропустишь также Шаг 3 с указанием олимпиады.",
                    reply_markup=skip_keyboard(),
                )
            else:
                await get_tags3(callback.message, user_id)
        elif current_step in (5, 5.1, 5.2):
            clear_keys(user_answers, ["tags", "customs"])
            await get_tags4(callback.message, user_id)
        elif current_step in (6, 6.1, 6.2, 6.3):
            await get_tags5(callback.message, user_id)
        await callback.answer()
        return

    if data == "skip":
        await callback.message.edit_reply_markup(None)
        if current_step == 0:
            user_answers["name"] = None
            await get_tags1(callback.message, user_id)
        elif current_step in (1, 1.1):
            user_answers["authors"] = []
            user_answers.pop("custom_authors", None)
            step[user_id] = 2
            await callback.message.answer(
                'Шаг 2. Добавь год олимпиады. Если не помнишь, нажми "Пропустить", '
                "однако тогда ты пропустишь также Шаг 3 с указанием олимпиады.",
                reply_markup=skip_keyboard(),
            )
        elif current_step == 2:
            user_answers["year"] = None
            await get_tags4(callback.message, user_id)
        elif current_step in (4, 4.1):
            user_answers["language"] = []
            user_answers.pop("custom_language", None)
            await get_tags5(callback.message, user_id)
        elif current_step == 5.1:
            user_answers["tags"] = []
            user_answers.pop("customs", None)
            step[user_id] = 6.1
            await callback.message.answer("Шаг 6. Как ты хочешь добавить задачу?", reply_markup=files_keyboard())
        await callback.answer()
        return

    if current_step in (1.1, 3.1, 4.1, 5.1):
        await handle_tags(callback, user_id)
        return

    if current_step == 6.1:
        await callback.message.edit_reply_markup(None)
        if data == "file":
            step[user_id] = 6.2
            await callback.message.answer("Пожалуйста, отправь файл с задачей.", reply_markup=onlyback_keyboard())
        elif data == "text":
            step[user_id] = 6.3
            await callback.message.answer("Пожалуйста, введи текст задачи.", reply_markup=onlyback_keyboard())
        elif data == "back":
            await get_tags5(callback.message, user_id)
        await callback.answer()
        return

    if current_step == 7.1:
        await callback.message.edit_reply_markup(None)
        if data == "file":
            step[user_id] = 7.2
            await callback.message.answer("Пожалуйста, отправь файл с ответом.", reply_markup=onlyback_keyboard())
        elif data == "text":
            step[user_id] = 7.3
            await callback.message.answer("Пожалуйста, введи текст ответа.", reply_markup=onlyback_keyboard())
        elif data == "back":
            step[user_id] = 6.1
            await callback.message.answer("Шаг 6. Как ты хочешь добавить задачу?", reply_markup=files_keyboard())
        await callback.answer()
        return

    await callback.answer()


@start_router.message()
async def answer_message(message: Message) -> None:
    user_id = message.from_user.id
    if user_id in search_step:
        await handle_search_input(message)
        return

    current_step = step.get(user_id)
    if current_step is None:
        return

    text = message.text or ""
    user_answers = answers.setdefault(user_id, {})

    if current_step == 0:
        user_answers["name"] = text.strip() or None
        await get_tags1(message, user_id)
    elif current_step == 1:
        await get_tags1(message, user_id)
    elif current_step == 2:
        if not text.isdigit():
            await message.answer("Пожалуйста, введи год числом.")
            return
        year = int(text)
        if 1750 <= year <= 2050:
            user_answers["year"] = year
            await get_tags3(message, user_id)
        else:
            await message.answer("Пожалуйста, введи корректный год.")
    elif current_step == 3:
        await get_tags3(message, user_id)
    elif current_step == 4:
        await get_tags4(message, user_id)
    elif current_step == 5:
        await get_tags5(message, user_id)
    elif current_step == 1.2:
        user_answers["custom_authors"] = [tag.strip() for tag in text.split(",")]
        await get_tags1(message, user_id)
    elif current_step == 3.2:
        user_answers.pop("olympiad", None)
        cleaned = text.strip()
        user_answers["custom_olympiad"] = cleaned
        await message.answer(
            f'Ты указал олимпиаду "{cleaned}". '
            'Если это верно, нажми "Готово". Если ты хочешь указать другую, выбери ее из списка.'
        )
        await get_tags3(message, user_id)
    elif current_step == 4.2:
        user_answers["custom_language"] = [tag.strip() for tag in text.split(",")]
        await get_tags4(message, user_id)
    elif current_step == 5.2:
        user_answers["customs"] = [tag.strip() for tag in text.split(",")]
        await get_tags5(message, user_id)
    elif current_step == 6.2:
        if message.document is None:
            await message.answer("Пожалуйста, отправь файл с задачей.", reply_markup=onlyback_keyboard())
            return
        user_answers["task_file_id"] = message.document.file_id
        user_answers["task_text"] = None
        step[user_id] = 7.1
        await message.answer("Шаг 7. Как ты хочешь добавить ответ на задачу?", reply_markup=files_keyboard())
    elif current_step == 6.3:
        task_text = text.strip()
        if not task_text:
            await message.answer("Пожалуйста, введи текст задачи.", reply_markup=onlyback_keyboard())
            return
        user_answers["task_text"] = task_text
        user_answers["task_file_id"] = None
        step[user_id] = 7.1
        await message.answer("Шаг 7. Как ты хочешь добавить ответ на задачу?", reply_markup=files_keyboard())
    elif current_step == 7.2:
        if message.document is None:
            await message.answer("Пожалуйста, отправь файл с ответом.", reply_markup=onlyback_keyboard())
            return
        user_answers["answer_file_id"] = message.document.file_id
        user_answers["answer_text"] = None
        await taskfile(message, user_id)
    elif current_step == 7.3:
        answer_text = text.strip()
        if not answer_text:
            await message.answer("Пожалуйста, введи текст ответа.", reply_markup=onlyback_keyboard())
            return
        user_answers["answer_text"] = answer_text
        user_answers["answer_file_id"] = None
        await taskfile(message, user_id)


async def taskfile(message: Message, user_id: int, is_file: bool = True) -> None:
    task_data = answers[user_id].copy()

    def _join_if_list(value):
        return ", ".join(value) if isinstance(value, list) else value

    title = task_data.get("name")
    task_text = task_data.get("task_text")
    task_file_id = task_data.get("task_file_id")
    answer_text = task_data.get("answer_text")
    answer_file_id = task_data.get("answer_file_id")

    add_task(
        user_id,
        title,
        task_text,
        task_file_id,
        answer_text,
        answer_file_id,
        _join_if_list(task_data.get("authors")),
        _join_if_list(task_data.get("tags")),
        task_data.get("olympiad"),
        task_data.get("year"),
        _join_if_list(task_data.get("language")),
    )

    conn = sqlite3.connect(DB)
    cur = conn.cursor()
    cur.execute("SELECT id FROM tasks ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    conn.close()

    if row and task_file_id:
        await ocr_new_task(row[0], task_file_id)

    await message.answer("Спасибо! Твоя задача добавлена в базу данных.")

    admin_text = (
        "Новая задача ожидает модерации!\n\n"
        f"Название: {title or 'Без названия'}\n"
        f"Прислал: {message.from_user.full_name} (@{message.from_user.username})"
    )
    for admin_id in adm:
        try:
            await bot.send_message(chat_id=admin_id, text=admin_text, parse_mode="HTML")
        except Exception as e:
            print(f"Не удалось отправить админу {admin_id}: {e}")

    step.pop(user_id, None)
    answers.pop(user_id, None)


async def ocr_new_task(task_id: int, file_id: str) -> None:
    temp_path = f"temp_{task_id}"
    try:
        file = await bot.get_file(file_id)
        await bot.download_file(file.file_path, temp_path)

        if file.file_path.endswith(".pdf"):
            images = convert_from_path(temp_path, dpi=200)
            text = "\n".join(
                pytesseract.image_to_string(img, lang="rus+eng")
                for img in images
            )
        else:
            img = Image.open(temp_path)
            text = pytesseract.image_to_string(img, lang="rus+eng")

        conn = sqlite3.connect(DB)
        conn.execute("UPDATE tasks SET task_text_ocr = ? WHERE id = ?", (text, task_id))
        conn.commit()
        conn.close()
        print(f"OCR задачи {task_id}: {len(text)} символов")
    except Exception as e:
        print(f"OCR задачи {task_id} failed: {e}")
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


async def main() -> None:
    init_db()
    ensure_moderation_tables()
    dp.startup.register(set_commands)
    web_runner = await start_web()

    dp.include_router(admin)
    dp.include_router(start_router)
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await dp.start_polling(bot)
    finally:
        await web_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())

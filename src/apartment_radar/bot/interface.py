import secrets
from html import escape

from aiogram import Router
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from . import actions
from .cards import send_card
from .criteria import STEPS, registry

COMMANDS = {
    "start": "Настроить поиск",
    "favorites": "Избранное",
    "export": "Скачать избранное в CSV",
    "status": "Мой поиск и уведомления",
    "search": "Найти квартиры",
    "settings": "Изменить условия поиска",
    "pause": "Приостановить уведомления",
    "resume": "Возобновить уведомления",
    "reset": "Сбросить условия поиска",
    "help": "Список команд",
}
ADMIN_COMMANDS = {"channels": "Каналы и стоп-слова"}
HELP = (
    "Здесь можно найти квартиру на долгий срок в Петербурге и подписаться на новые объявления.\n\n"
    + "\n".join(f"/{name} — {label}" for name, label in COMMANDS.items())
)


def keyboard(data, rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=title, callback_data=f"{data['stamp']}:{action}:{index}")
                for title, action, index in row
            ]
            for row in rows
        ]
    )


async def screen(state, scene, **values):
    await state.update_data(scene=scene, stamp=secrets.randbits(48), **values)
    return await state.get_data()


class Interface:
    def __init__(self, repo, steps=STEPS):
        self.repo = repo
        self.steps = steps

    def steps_for(self):
        return registry(self.steps)

    def router(self):
        router = Router()
        router.message.register(self.message)
        router.callback_query.register(self.callback)
        router.my_chat_member.register(self.membership)
        return router

    async def membership(self, event):
        if event.chat.type == "private":
            if event.new_chat_member.status == "kicked":
                self.repo.active(event.chat.id, False)

    async def message(self, message: Message, state: FSMContext):
        if message.chat.type != "private" or not message.from_user:
            return
        uid = message.from_user.id
        text = (message.text or "").strip()
        cmd = text.partition(" ")[0].split("@")[0].lower()
        self.repo.register(uid, message.chat.id)
        admin = uid in self.repo.settings.admins
        help_text = HELP + ("\n/channels — каналы и стоп-слова" if admin else "")
        if cmd == "/help":
            await message.answer(help_text)
        elif cmd == "/channels":
            if admin:
                await actions.channels_menu(self.repo, message, uid, state, screen, keyboard)
            else:
                await message.answer("Команда доступна только администратору.")
        elif cmd == "/favorites":
            await actions.favorites(self.repo, message, uid, state, screen, keyboard)
        elif cmd == "/export":
            await actions.export(self.repo, message, uid)
        elif cmd == "/start":
            await message.answer(help_text)
            await self.begin(message, state, uid)
        elif cmd == "/status":
            data = await state.get_data()
            if data.get("scene") in {"ask", "settings", "confirm"}:
                await message.answer(
                    self.profile_text(*self.repo.profile(uid))
                    + "\n\nИзменения сохранятся после подтверждения."
                )
            else:
                await self.status(message, state, uid)
        elif cmd == "/pause":
            self.repo.pause(uid)
            await state.clear()
            await self.status(message, state, uid)
        elif cmd == "/resume":
            saved = self.repo.criteria(uid)
            if saved is None:
                await self.begin(message, state, uid)
            else:
                self.repo.resume(uid)
                await self.status(message, state, uid)
        elif cmd == "/reset":
            self.repo.save(uid, None)
            await state.clear()
            await message.answer(
                "Настройки поиска сброшены, уведомления выключены. Чтобы начать заново, отправьте /start."
            )
        elif cmd in {"/search", "/settings"}:
            saved = self.repo.criteria(uid)
            if saved is None:
                await self.begin(message, state, uid)
            elif cmd == "/search":
                await self.page(message, state, uid)
            else:
                await state.set_data({"draft": dict(saved)})
                await self.settings(message, state)
        else:
            data = await state.get_data()
            if data.get("scene") == "note":
                return await actions.note(self.repo, message, uid, data, text, state)
            if data.get("scene") in ("words", "add"):
                return await actions.admin_text(
                    self.repo, message, uid, state, screen, keyboard, data, text
                )
            if data.get("scene") == "ask" and self.steps_for()[data["index"]].searchable:
                return await self.ask(message, state, data["index"], text)
            if data.get("scene") == "ask" and self.steps_for()[data["index"]].kind == "number":
                try:
                    value = self.steps_for()[data["index"]].parse(text)
                except ValueError as exc:
                    await message.answer(escape(str(exc)))
                    return
                await self.advance(message, state, data, value)
            else:
                await message.answer(
                    "Выберите ответ под последним вопросом. Список команд откроется по /help."
                )

    async def begin(self, message, state, uid):
        await state.set_data(
            {
                "draft": dict(self.repo.criteria(uid) or {}),
                "single": False,
            }
        )
        await self.ask(message, state, 0)

    def profile_text(self, saved, enabled):
        lines = ["<b>Мой поиск</b>"]
        if saved is None:
            lines.append("Поиск пока не настроен. Уведомления выключены.")
        else:
            for step in registry(self.steps):
                if saved.get(step.name) is None and step.name not in (
                    "max_price",
                    "rooms",
                ):
                    continue
                value = saved.get(step.name)
                label = "Цена в месяц" if step.name == "max_price" else step.label
                lines.append(
                    escape(label)
                    + " — "
                    + (escape(step.describe(value)[:420]) if value is not None else "не важно")
                )
            if not saved.get("budget"):
                lines.append("Бюджет без коммунальных платежей")
            if not saved.get("sort"):
                lines.append("Сначала свежие объявления")
            lines.append("Уведомления включены" if enabled else "Уведомления на паузе")
        return "\n".join(lines)

    async def status(self, message, state, uid):
        data = await screen(state, "status")
        saved, enabled = self.repo.profile(uid)
        if saved is None:
            rows = [[("Настроить поиск", 12, 0)]]
        else:
            toggle = ("Поставить на паузу", 10, 0) if enabled else ("Включить уведомления", 11, 0)
            rows = [[("Найти квартиры", 6, 0), ("Изменить критерии", 4, 0)], [toggle]]
        await message.answer(
            self.profile_text(saved, enabled),
            reply_markup=keyboard(data, rows),
        )

    async def ask(self, message, state, index, search=""):
        data = await state.get_data()
        step = self.steps_for()[index]
        options = list(step.choices(self.repo))
        if search and search != "*":
            options = [
                x
                for x in options
                if search.casefold().replace("ё", "е") in x.casefold().replace("ё", "е")
            ]
        data = await screen(state, "ask", index=index, options=options, offset=0)
        await message.answer(
            step.prompt
            + (
                " По этому названию ничего не нашлось. Попробуйте ввести пару букв."
                if step.searchable and not options
                else ""
            ),
            reply_markup=self.answers(data),
        )

    def answers(self, data):
        step = self.steps_for()[data["index"]]
        selected = data["draft"].get(step.name)
        rows = []
        start, options = data["offset"], data["options"]
        if step.kind != "number":
            for index in range(start, min(start + 8, len(options))):
                value = options[index]
                checked = value in (selected or []) if step.kind == "multi" else value == selected
                title = "Студия" if value == "студия" else str(value)
                rows.append([(("✅ " if checked else "") + title, 1, index)])
            nav = []
            if start:
                nav.append(("Назад", 8, start - 8))
            if start + 8 < len(options):
                nav.append(("Далее", 8, start + 8))
            if nav:
                rows.append(nav)
        rows.append([(("✅ " if step.kind == "multi" and not selected else "") + "Не важно", 0, 0)])
        if step.kind == "multi":
            rows.append([("Готово", 2, 0)])
        return keyboard(data, rows)

    async def advance(self, message, state, data, value):
        draft = dict(data["draft"])
        draft[self.steps_for()[data["index"]].name] = value
        await state.update_data(draft=draft)
        if data.get("single") or data["index"] + 1 == len(self.steps):
            data = await screen(state, "confirm")
            parts = [
                f"{s.label} — {s.describe(draft[s.name])}"
                for s in self.steps_for()
                if draft.get(s.name) is not None
            ]
            summary = "<b>Условия поиска</b>\n" + escape(
                ("\n".join(parts) or "Любая цена и планировка")[:900]
            )
            await message.answer(
                summary
                + "\n\nНажмите «Искать», чтобы сохранить условия, или «Изменить», чтобы добавить фильтры.",
                reply_markup=keyboard(data, [[("Искать", 3, 0), ("Изменить", 4, 0)]]),
            )
        else:
            await self.ask(message, state, data["index"] + 1)

    async def settings(self, message, state):
        data = await screen(state, "settings", single=True)
        rows = [[(s.label, 5, i)] for i, s in enumerate(self.steps_for())]
        await message.answer("Что хотите изменить в поиске?", reply_markup=keyboard(data, rows))

    async def callback(self, query: CallbackQuery, state: FSMContext):
        try:
            await query.answer()
        except TelegramBadRequest:
            return
        uid, message = query.from_user.id, query.message
        if (
            not message
            or isinstance(message, InaccessibleMessage)
            or message.chat.type != "private"
            or message.chat.id != uid
        ):
            return
        if (query.data or "").startswith("c:"):
            return await actions.handle_card(self.repo, message, uid, query.data, state)
        data = await state.get_data()
        try:
            stamp, action, index = map(int, (query.data or "").split(":"))
        except ValueError:
            return
        if data.get("stamp") != stamp:
            if self.repo.criteria(uid) is None and not data:
                await self.begin(message, state, uid)
            return
        scene = data["scene"]
        if scene in ("admin", "feed"):
            return await actions.admin_callback(
                self.repo, message, uid, state, screen, keyboard, data, action, index
            )
        if scene == "favorites":
            if action == 25 and 0 <= index <= 4:
                await actions.favorites(
                    self.repo, message, uid, state, screen, keyboard, None if index == 4 else index
                )
            if action == 24 and index >= 0 and abs(index - data["offset"]) == 5:
                await actions.favorites(
                    self.repo, message, uid, state, screen, keyboard, data["status"], index
                )
            return
        if scene == "ask":
            await self.choice(message, state, data, action, index)
        elif scene == "settings" and action == 5 and 0 <= index < len(self.steps_for()):
            await self.ask(message, state, index)
        elif scene == "confirm":
            if action == 3:
                self.repo.save(uid, data["draft"], enabled=self.repo.profile(uid)[1])
                await self.page(message, state, uid, ask_push=True)
            elif action == 4:
                await self.settings(message, state)
        elif scene in {"page", "status"}:
            if action == 9:
                await self.status(message, state, uid)
            elif scene == "status" and action == 12:
                await self.begin(message, state, uid)
            elif action in {10, 11}:
                if action == 10:
                    self.repo.pause(uid)
                elif self.repo.criteria(uid) is not None:
                    self.repo.resume(uid)
                await self.status(message, state, uid)
            elif action == 4:
                await state.update_data(draft=dict(self.repo.criteria(uid) or {}))
                await self.settings(message, state)
            elif action in (6, 7, 14):
                mode = {6: "matches", 7: "unknown", 14: "unclassified"}[action]
                cursor = data["cursor"] if scene == "page" and mode == data["mode"] else None
                await self.page(message, state, uid, mode, cursor)

    async def choice(self, message, state, data, action, index):
        step = self.steps_for()[data["index"]]
        options = data["options"]
        if action == 8 and 0 <= index < len(options):
            data["offset"] = index
        elif action == 0 and step.kind != "multi":
            await self.advance(message, state, data, None)
            return
        elif action == 2 and step.kind == "multi":
            await self.advance(message, state, data, step.parse(data["draft"].get(step.name) or []))
            return
        elif action == 1 and step.kind == "list" and 0 <= index < len(options):
            await self.advance(message, state, data, step.parse(options[index]))
            return
        elif step.kind == "multi" and (action == 0 or action == 1 and 0 <= index < len(options)):
            selected = set(data["draft"].get(step.name) or [])
            if action == 0:
                selected.clear()
            else:
                selected.symmetric_difference_update([options[index]])
            data["draft"][step.name] = [v for v in step.choices(self.repo) if v in selected]
        else:
            return
        data["stamp"] = secrets.randbits(48)
        await state.set_data(data)
        try:
            await message.edit_reply_markup(reply_markup=self.answers(data))
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message.lower():
                raise

    async def page(self, message, state, uid, mode="matches", cursor=None, ask_push=False):
        criteria = self.repo.criteria(uid)
        if criteria is None:
            await self.begin(message, state, uid)
            return
        steps = self.steps_for()
        cards, more, counts, next_cursor = self.repo.search(uid, criteria, steps, mode, cursor)
        if mode == "matches" and not cards and counts["unknown"]:
            mode = "unknown"
            cards, more, counts, next_cursor = self.repo.search(uid, criteria, steps, mode)
        sent = 0
        for card in cards:
            if not self.repo.reserve(uid, card.id):
                continue
            try:
                await send_card(message.bot, uid, card, self.repo.settings)
            except (TelegramForbiddenError, TelegramBadRequest, TelegramRetryAfter):
                self.repo.delivery(uid, card.id, None)
                raise
            except (TelegramNetworkError, TelegramServerError):
                self.repo.delivery(uid, card.id, "uncertain")
                raise
            self.repo.delivery(uid, card.id, "sent")
            sent += 1
        data = await screen(state, "page", mode=mode, cursor=next_cursor)
        rows = []
        if more:
            rows.append(
                [("Показать ещё", {"matches": 6, "unknown": 7, "unclassified": 14}[mode], 0)]
            )
        if mode == "matches" and counts["unknown"]:
            if not more:
                rows.append([("Показать ещё", 7, 0)])
            rows.append([(f"Без параметров ({counts['unknown']})", 7, 0)])
        if mode != "unclassified" and counts["unclassified"]:
            rows.append([(f"Неопознанные ({counts['unclassified']})", 14, 0)])
        rows.append([("Изменить критерии", 4, 0), ("Мой поиск", 9, 0)])
        title = {
            "matches": "Подходящие квартиры",
            "unknown": "Есть что уточнить у автора",
            "unclassified": "Срок аренды не указан",
        }[mode]
        footer = (
            f"{title} · показано {sent}"
            if sent
            else "Новых подходящих квартир пока нет. Попробуйте изменить цену или район в /settings."
        )
        saved, enabled = self.repo.profile(uid)
        if ask_push:
            footer += "\nПолучать новые объявления по этим условиям?"
            rows.insert(0, [("Да, уведомлять", 11, 0), ("Нет, без уведомлений", 10, 0)])
        await message.answer(
            self.profile_text(saved, enabled) + "\n\n" + footer,
            reply_markup=keyboard(data, rows),
        )

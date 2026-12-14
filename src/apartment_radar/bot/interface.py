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
from .criteria import DAILY, MODES, STEPS, registry

COMMANDS = {
    "start": "Настроить поиск",
    "mode": "Режим аренды",
    "favorites": "Избранное",
    "export": "Выгрузить избранное",
    "status": "Мой поиск и уведомления",
    "search": "Найти квартиры",
    "settings": "Изменить один параметр",
    "pause": "Приостановить уведомления",
    "resume": "Возобновить уведомления",
    "reset": "Сбросить критерии",
    "help": "Список команд",
}
ADMIN_COMMANDS = {"channels": "Каналы и стоп-слова"}
HELP = "Ищу квартиры для длительной и посуточной аренды.\n\n" + "\n".join(
    f"/{name} — {label}" for name, label in COMMANDS.items()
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

    def steps_for(self, data):
        return registry(data.get("segment", "long"), self.steps)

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
        elif cmd == "/mode":
            data = await screen(state, "mode")
            await message.answer(
                "Выберите режим. У каждого свои настройки и уведомления.",
                reply_markup=keyboard(data, [[("Длительно", 13, 0), ("Посуточно", 13, 1)]]),
            )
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
                    self.profile_text(*self.repo.profile(uid), self.repo.mode(uid))
                    + "\n\nВы редактируете критерии. Изменения вступят в силу после подтверждения."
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
                MODES[self.repo.mode(uid)] + " · Критерии сброшены. Начать заново — /start."
            )
        elif cmd in {"/search", "/settings"}:
            saved = self.repo.criteria(uid)
            if saved is None:
                await self.begin(message, state, uid)
            elif cmd == "/search":
                await self.page(message, state, uid)
            else:
                await state.set_data({"draft": dict(saved), "segment": self.repo.mode(uid)})
                await self.settings(message, state)
        else:
            data = await state.get_data()
            if data.get("scene") == "note":
                return await actions.note(self.repo, message, uid, data, text, state)
            if data.get("scene") in ("words", "add"):
                return await actions.admin_text(
                    self.repo, message, uid, state, screen, keyboard, data, text
                )
            if data.get("scene") == "ask" and self.steps_for(data)[data["index"]].searchable:
                return await self.ask(message, state, data["index"], text)
            if data.get("scene") == "ask" and self.steps_for(data)[data["index"]].kind == "number":
                try:
                    value = self.steps_for(data)[data["index"]].parse(text)
                except ValueError as exc:
                    await message.answer(escape(str(exc)))
                    return
                await self.advance(message, state, data, value)
            else:
                await message.answer("Используйте кнопки под вопросом или команду /help.")

    async def begin(self, message, state, uid):
        await state.set_data(
            {
                "draft": dict(self.repo.criteria(uid) or {}),
                "single": False,
                "segment": self.repo.mode(uid),
            }
        )
        await self.ask(message, state, 0)

    def profile_text(self, saved, enabled, mode="long"):
        lines = ["<b>Мой поиск</b> · " + MODES[mode]]
        if saved is None:
            lines.append("Сначала выберите критерии. Уведомления выключены.")
        else:
            for step in registry(mode, self.steps):
                if saved.get(step.name) is None and step.name not in (
                    "max_price",
                    "rooms",
                    "max_daily",
                    "guests",
                ):
                    continue
                value = saved.get(step.name)
                label = (
                    "Цена в месяц без КУ"
                    if step.name == "max_price" and saved.get("budget") != "Всё включено"
                    else step.label
                )
                lines.append(
                    escape(label)
                    + " — "
                    + (escape(step.describe(value)[:420]) if value is not None else "не важно")
                )
            if mode == "long" and not saved.get("budget"):
                lines.append("Бюджет · только база")
            if not saved.get("sort"):
                lines.append("Сортировка · сначала новые")
            lines.append("🔔 Уведомления включены" if enabled else "🔕 Уведомления на паузе")
        return "\n".join(lines)

    async def status(self, message, state, uid):
        data = await screen(state, "status", segment=self.repo.mode(uid))
        saved, enabled = self.repo.profile(uid)
        if saved is None:
            rows = [[("Настроить поиск", 12, 0)]]
        else:
            toggle = ("Поставить на паузу", 10, 0) if enabled else ("Включить уведомления", 11, 0)
            rows = [[("Найти квартиры", 6, 0), ("Изменить критерии", 4, 0)], [toggle]]
        other = "daily" if self.repo.mode(uid) == "long" else "long"
        other_info = (
            "\n" + MODES[other] + " · уведомления тоже включены"
            if self.repo.profile(uid, other)[1]
            else ""
        )
        await message.answer(
            self.profile_text(saved, enabled, self.repo.mode(uid))
            + other_info.replace("тоже ", "" if not enabled else "тоже "),
            reply_markup=keyboard(data, rows),
        )

    async def ask(self, message, state, index, search=""):
        data = await state.get_data()
        step = self.steps_for(data)[index]
        options = list(step.choices(self.repo))
        if search and search != "*":
            options = [
                x
                for x in options
                if search.casefold().replace("ё", "е") in x.casefold().replace("ё", "е")
            ]
        data = await screen(state, "ask", index=index, options=options, offset=0)
        await message.answer(
            step.prompt + (" Ничего не найдено." if step.searchable and not options else ""),
            reply_markup=self.answers(data),
        )

    def answers(self, data):
        step = self.steps_for(data)[data["index"]]
        selected = data["draft"].get(step.name)
        rows = []
        if data["index"] == 0 and not data.get("single"):
            rows.append(
                [
                    (("✅ " if data.get("segment") == key else "") + title, 13, i)
                    for i, (key, title) in enumerate(MODES.items())
                ]
            )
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
        draft[self.steps_for(data)[data["index"]].name] = value
        await state.update_data(draft=draft)
        if data.get("single") or data["index"] + 1 == len(
            DAILY if data["segment"] == "daily" else self.steps
        ):
            data = await screen(state, "confirm")
            parts = [
                s.describe(draft[s.name])
                for s in self.steps_for(data)
                if draft.get(s.name) is not None
            ]
            summary = (
                MODES[data["segment"]]
                + " · Ищу "
                + escape((", ".join(parts) or "любая цена и формат")[:900])
            )
            await message.answer(
                summary
                + "\n«Искать» сохранит параметры. Дополнительные фильтры доступны через «Изменить».",
                reply_markup=keyboard(data, [[("Искать", 3, 0), ("Изменить", 4, 0)]]),
            )
        else:
            await self.ask(message, state, data["index"] + 1)

    async def settings(self, message, state):
        data = await screen(state, "settings", single=True)
        rows = [[(s.label, 5, i)] for i, s in enumerate(self.steps_for(data))]
        await message.answer("Какой параметр изменить?", reply_markup=keyboard(data, rows))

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
        if (
            action == 13
            and index in (0, 1)
            and (scene == "mode" or (scene == "ask" and data["index"] == 0))
        ):
            self.repo.switch(uid, list(MODES)[index])
            if scene == "mode" and self.repo.criteria(uid) is not None:
                await self.status(message, state, uid)
            else:
                await self.begin(message, state, uid)
            return
        if scene == "ask":
            await self.choice(message, state, data, action, index)
        elif scene == "settings" and action == 5 and 0 <= index < len(self.steps_for(data)):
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
        step = self.steps_for(data)[data["index"]]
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
        segment = self.repo.mode(uid)
        steps = registry(segment, self.steps)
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
        data = await screen(state, "page", mode=mode, segment=segment, cursor=next_cursor)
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
            "unknown": "Нужна проверка",
            "unclassified": "Срок не определён",
        }[mode]
        footer = (
            f"{title} · показано {sent}"
            if sent
            else "Новых подходящих квартир пока нет. Попробуйте ослабить фильтры."
        )
        saved, enabled = self.repo.profile(uid)
        if ask_push:
            footer += "\nПолучать новые совпадения в этом режиме?"
            rows.insert(0, [("Да, уведомлять", 11, 0), ("Нет, без уведомлений", 10, 0)])
        await message.answer(
            self.profile_text(saved, enabled, segment) + "\n\n" + footer,
            reply_markup=keyboard(data, rows),
        )

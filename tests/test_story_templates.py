"""Şablon yoxlamaları. Heç bir API çağırışı etmir."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageDraw

from smm import bot, config, db, imager


STORIES = ["az10", "az11", "az12", "az13", "az14"]


class StoryTemplates(unittest.TestCase):
    def test_active_files(self):
        entries = json.loads(config.TEMPLATE_CONFIG_PATH.read_text(encoding="utf-8"))
        files = {p.name for p in config.TEMPLATES_DIR.glob("template*.png")}
        self.assertEqual(files, {v["file"] for v in entries.values()})
        removed = "223f5a1b387f54461145b1e909736b98d6f12872cbda4e9b83a27e38e94c5bd2"
        for n in range(1, 15):
            spec = entries[f"az{n}"]
            self.assertEqual(spec["file"], f"template{n}.png")
            path = config.TEMPLATES_DIR / spec["file"]
            self.assertNotEqual(hashlib.sha256(path.read_bytes()).hexdigest(), removed)
            with Image.open(path) as image:
                self.assertEqual(image.size, (1080, 1080 if n < 10 else 1920))

    def test_existing_posts_and_rotation_migrate_once(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            config, "DB_PATH", Path(tmp) / "existing.db"
        ):
            with db._conn() as c:
                c.executescript(db.SCHEMA)
            previous = ["az6", "az7", "az8", "az11", "az15", "ru2"]
            posts = [db.add_post("", "", "", "Sitat", key, key + ".png") for key in previous]
            db.set_state("az_tpl_last", "az7")
            db.set_state("az_daily_tpl_last", "az15")
            plan = {"az_tpl": "az15", "ru_tpl": "ru1", "slots": [{"sent": True}]}
            db.set_state(bot.DAILY_STATE_KEY, json.dumps(plan))
            db.init()
            db.init()
            plan["az_tpl"] = "az14"
            self.assertEqual(json.loads(db.get_state(bot.DAILY_STATE_KEY)), plan)
            self.assertEqual([db.get_post(i)["image_subtext"] for i in posts],
                             ["az6", "az7", "az7", "az10", "az14", "ru2"])
            self.assertEqual([db.get_post(i)["image_path"] for i in posts],
                             [key + ".png" for key in previous])
            self.assertEqual(bot._next_az_template(), "az7")
            self.assertEqual(bot._next_daily_template(), "az1")

    def test_pending_removed_template_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            config, "DB_PATH", Path(tmp) / "existing.db"
        ):
            with db._conn() as c:
                c.executescript(db.SCHEMA)
            slots = [{"kind": "az", "post_id": 1, "sent": True},
                     {"kind": "chakra", "post_id": 2}, {"kind": "ru", "post_id": 3}]
            db.set_state(bot.DAILY_STATE_KEY, json.dumps({"az_tpl": "az7", "slots": slots}))
            db.init()
            slots[1].pop("post_id")
            self.assertEqual(json.loads(db.get_state(bot.DAILY_STATE_KEY))["slots"], slots)

    def test_menu_and_saved_keys(self):
        entries = json.loads(config.TEMPLATE_CONFIG_PATH.read_text(encoding="utf-8"))
        keyboard = bot._template_keyboard("tplaz2:custom")
        keys = [b.callback_data for row in keyboard.inline_keyboard for b in row]
        az = [key for key, spec in entries.items() if spec["lang"] == "az"]
        self.assertEqual(az, [f"az{n}" for n in range(1, 15)])
        self.assertEqual(keys, [f"tplaz2:custom:{key}" for key in ["auto", *az]])
        self.assertEqual(bot.AZ_TEMPLATE_ROTATION, az)
        for key in STORIES:
            self.assertIn(key, az)
            self.assertEqual(bot._resolve_template(key), key)

    def test_rotation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            config, "DB_PATH", Path(tmp) / "test.db"
        ):
            db.init()
            for i, key in enumerate([*bot.AZ_TEMPLATE_ROTATION, "az1"]):
                self.assertEqual(bot._next_az_template(), key)
                plan = bot._new_batch_plan()
                self.assertEqual(plan["az_tpl"], key)
                self.assertEqual(plan["ru_tpl"], ["ru1", "ru2"][i % 2])

    def test_story_layouts(self):
        quotes = [
            "Sabahın ilk sətrini bu gün yaz",
            "Düşüncələrimizdən azad olanda özümüzü daha aydın görürük",
            "Özünə qaytardığın o kiçik diqqət sabah ən böyük sevincinə çevrilə bilər",
        ]
        for key in STORIES:
            cfg = imager._load_template_config(key)
            spec = cfg["quote"]
            font_path = str(config.TEMPLATES_DIR / cfg["font"])
            with Image.open(config.TEMPLATES_DIR / cfg["file"]) as picture:
                self.assertEqual(picture.size, (1080, 1920))
                self.assertEqual(list(picture.size), cfg["size"])
                draw = ImageDraw.Draw(picture)
                for quote in quotes:
                    with self.subTest(template=key, quote=quote):
                        font, lines, step = imager._fit_text(draw, quote, font_path, spec)
                        self.assertEqual(" ".join(lines), quote)
                        self.assertLessEqual(len(lines), spec["max_lines"])
                        self.assertLessEqual(len(lines) * step, spec["box_bottom"] - spec["box_top"])
                        for line in lines:
                            self.assertLessEqual(draw.textlength(line, font=font), spec["max_width"])

    def test_sample_lines(self):
        samples = {
            "az10": ["Dalğalar üzdədir,", "dərinlikdə sükut var"],
            "az11": ["Bəzən bir cümlədə", "öz ömrünü", "oxuyursan"],
            "az12": ["Sabahın", "ilk sətrini", "bu gün yaz"],
            "az13": ["Duman dağın", "ucalığından", "heç nə almır"],
            "az14": ["Bir çiçəyin ətri səni", "uşaqlığına qaytara bilər"],
        }
        draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        for key, expected in samples.items():
            with self.subTest(template=key):
                cfg = imager._load_template_config(key)
                self.assertFalse(cfg["quote"]["uppercase"])
                _, lines, _ = imager._fit_text(
                    draw, " ".join(expected), str(config.TEMPLATES_DIR / cfg["font"]),
                    cfg["quote"])
                self.assertEqual(lines, expected)


class ManualSelection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message = SimpleNamespace(chat_id=1, reply_text=AsyncMock(), edit_text=AsyncMock())
        self.query = SimpleNamespace(answer=AsyncMock(), message=self.message)
        self.update = SimpleNamespace(message=self.message, callback_query=self.query,
                                      effective_user=SimpleNamespace(id=123))
        self.context = SimpleNamespace(bot=AsyncMock(), user_data={}, args=[])
        self.enterContext(patch.object(config, "TELEGRAM_ADMIN_IDS", [123]))

    async def click(self, data):
        self.query.data = data
        await bot.on_button(self.update, self.context)
        return self.message.edit_text.await_args.kwargs.get("reply_markup")

    async def test_manual_menu_and_back(self):
        await bot.cmd_sablon(self.update, self.context)
        menu = self.message.reply_text.await_args.kwargs["reply_markup"]
        keys = [b.callback_data for row in menu.inline_keyboard for b in row]
        self.assertEqual(keys, [f"pick2:az{n}" for n in range(1, 15)])
        await bot.cmd_start(self.update, self.context)
        start = self.message.reply_text.await_args.kwargs["reply_markup"]
        self.assertEqual(await self.click(start.inline_keyboard[0][0].callback_data), menu)
        for key in keys:
            topics = await self.click(key)
            buttons = [b.callback_data for row in topics.inline_keyboard for b in row]
            self.assertLessEqual(max(len(b.encode()) for b in buttons), 64)
            self.assertEqual(await self.click(buttons[-1]), menu)

    async def test_parallel_menus_keep_their_template(self):
        first = await self.click("pick2:az13")
        second = await self.click("pick2:az14")
        with patch.object(bot, "_generate_and_send", new_callable=AsyncMock) as generate:
            await self.click(first.inline_keyboard[0][0].callback_data)
            self.assertEqual(generate.await_args.args[-3:],
                             (bot.TOPIC_MENU[0][2], "az", "az13"))
            await self.click(second.inline_keyboard[-2][0].callback_data)
            self.assertEqual(generate.await_args.args[-3:], (None, "az", "az14"))

    async def test_old_buttons_refresh_the_menu(self):
        with patch.object(bot, "_generate_and_send", new_callable=AsyncMock) as generate:
            for key in ("pick:az7", "tplaz:auto:az8", "tplaz:custom:az15"):
                menu = await self.click(key)
                self.assertEqual(menu, bot._template_keyboard("pick2"))
            generate.assert_not_awaited()

    async def test_no_unknown_or_unauthorized_selection(self):
        with patch.object(bot, "_generate_and_send", new_callable=AsyncMock) as generate:
            await self.click("tplaz2:auto:az99")
            generate.assert_not_awaited()
        self.message.edit_text.reset_mock()
        self.update.effective_user.id = 321
        await bot.cmd_sablon(self.update, self.context)
        self.query.data = "pick2:az13"
        await bot.on_button(self.update, self.context)
        self.message.reply_text.assert_not_awaited()
        self.message.edit_text.assert_not_awaited()

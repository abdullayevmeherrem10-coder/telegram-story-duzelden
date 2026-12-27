"""Telegram bot — stat postlarının yaradılması və təsdiq axını.

Əmrlər:
  /yeni [mövzu]  - yeni stat postu yarat (mövzu və şablon seçimi ilə)
  /sablon        - əvvəlcə AZ şablonunu, sonra mövzunu seç
  /rusca [mövzu] - rusca stat postu (şablon növbə ilə: ru1 ↔ ru2)
  /gundelik      - günün post paketini indi hazırla (2 ümumi + 2 enerji + 1 rus)

Şablonlar: gündəlik paketdə AZ statları gün-gün növbələşir — bir gün hamısı
eyni şablondadır, növbəti gün AZ_TEMPLATE_ROTATION üzrə dəyişir.
/yeni ilə tək post yaradanda şablon soruşulur. Rusca statlar template_ru1 və
template_ru2 (AZ 1/2-nin rusca versiyaları) arasında gün-gün növbələşir.
  /siyahi        - son postlar və statusları
  /yardim        - əmrlərin siyahısı

Hər gün DAILY_POST_TIME vaxtında bot avtomatik günün paketini hazırlayıb
təsdiq üçün göndərir. Şəbəkə və ya AI xətası olsa, çatmayan postları özü
tamamlayır (bax _run_batch, daily_watchdog).
"""
import asyncio
import datetime
import json
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import (
    Bot,
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.error import NetworkError, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from . import brain, config, db, imager
from .net import RetryingRequest

logger = logging.getLogger(__name__)

STATUS_LABELS = {
    "pending": "⏳ Gözləyir",
    "approved": "✅ Təsdiqlənib",
    "rejected": "❌ Rədd edilib",
    "published": "📤 Paylaşılıb",
}

# Model keçidi barədə sonuncu bildirilən model (təkrar spam olmasın deyə)
_notified_model: str | None = None

# Şablonlar (template_config.json açarları)
TPL_AZ1, TPL_AZ2, TPL_AZ3, TPL_AZ4, TPL_AZ5 = "az1", "az2", "az3", "az4", "az5"
TPL_AZ6, TPL_AZ7, TPL_AZ8, TPL_AZ9, TPL_AZ10 = "az6", "az7", "az8", "az9", "az10"
TPL_AZ11, TPL_AZ12, TPL_AZ13, TPL_AZ14 = "az11", "az12", "az13", "az14"
TPL_RU1, TPL_RU2 = "ru1", "ru2"
# /yeni menyusu və hər iki AZ növbəsi eyni sıradan istifadə edir.
TEMPLATE_LABELS = {
    TPL_AZ1: "1️⃣ Template 1",
    TPL_AZ2: "2️⃣ Template 2",
    TPL_AZ3: "3️⃣ Template 3",
    TPL_AZ4: "4️⃣ Template 4",
    TPL_AZ5: "5️⃣ Template 5",
    TPL_AZ6: "6️⃣ Template 6",
    TPL_AZ7: "7️⃣ Template 7",
    TPL_AZ8: "8️⃣ Template 8",
    TPL_AZ9: "9️⃣ Template 9",
    TPL_AZ10: "🌊 10 · Dəniz",
    TPL_AZ11: "📖 11 · Kitab",
    TPL_AZ12: "📝 12 · Ağ vərəq",
    TPL_AZ13: "🏔️ 13 · Dağlar",
    TPL_AZ14: "🪻 14 · Lavanda",
}
AZ_TEMPLATE_ROTATION = list(TEMPLATE_LABELS)
RU_TEMPLATE_ROTATION = [TPL_RU1, TPL_RU2]
TEMPLATE_PROMPT = (
    "🖼 Şablonu seç\n\n"
    "1–9 · Kvadrat (1:1)\n"
    "10–14 · Hekayə (9:16)\n\n"
    "Seçimin yalnız bu posta aiddir. Avtomatik növbə dəyişmir."
)


def _next_template(pool: list[str], state_key: str) -> str:
    """pool-dan növbəti şablonu qaytarır və onu bazada yadda saxlayır.

    Bazada indeks yox, SON İSTİFADƏ OLUNAN şablonun açarı saxlanılır
    (məs. "az5"). Beləcə siyahının sonuna yeni şablon əlavə olunanda növbə
    pozulmur: az5-dən sonra az6 gəlir, 1-ə qayıtmır. (Köhnə indeks sayğacı
    siyahı 5 uzunluğunda olanda 5-dən sonra sıfırlanırdı — ona görə template
    6–10 əlavə olunandan sonra növbə yenidən 1-dən başlamışdı.)

    Köhnə "<state_key>_idx" sayğacı varsa, ondan bir dəfəlik köçürülür.
    """
    last = db.get_state(state_key)
    if last not in pool:
        old_idx = db.get_state(state_key.removesuffix("_last") + "_idx")
        if old_idx is not None:
            # köhnə sayğac "növbəti" indeksi saxlayırdı → sonuncu = idx - 1
            last = pool[(int(old_idx) - 1) % len(pool)]
    if last in pool:
        nxt = pool[(pool.index(last) + 1) % len(pool)]
    else:
        nxt = pool[0]
    db.set_state(state_key, nxt)
    return nxt


def _next_az_template() -> str:
    """Tək AZ postu üçün növbəti şablon (sonuncu bazada saxlanılır)."""
    return _next_template(AZ_TEMPLATE_ROTATION, "az_tpl_last")


def _next_daily_template() -> str:
    """Günün paketi üçün ayrıca AZ növbəsi."""
    return _next_template(AZ_TEMPLATE_ROTATION, "az_daily_tpl_last")


def _next_ru_template() -> str:
    """Tək rusca post üçün növbəti şablon (ru1 ↔ ru2)."""
    return _next_template(RU_TEMPLATE_ROTATION, "ru_tpl_last")


def _next_daily_ru_template() -> str:
    """Günün paketindəki rusca post üçün şablon: bir gün ru1, növbəti gün ru2."""
    return _next_template(RU_TEMPLATE_ROTATION, "ru_daily_tpl_last")


def _is_ru_template(template: str | None) -> bool:
    return bool(template) and template.startswith("ru")


def _resolve_template(template: str | None) -> str:
    """Bazadakı şablon açarını mövcud şablona çevirir.

    Köhnə/mövcud olmayan açar ("az", "ru", köhnə nömrələmə) gələrsə dilə
    uyğun növbədən şablon götürülür.
    """
    known = set(AZ_TEMPLATE_ROTATION) | set(RU_TEMPLATE_ROTATION)
    if template in known:
        return template
    return _next_ru_template() if _is_ru_template(template) else _next_az_template()


# Tək-tək post yaratmaq üçün mövzu seçimləri (/yeni və /rusca menyusu).
# (açar, düymə yazısı, AI-yə göndərilən tam mövzu) — brand_profile-dakı 16 sütun.
TOPIC_MENU = [
    ("reln",     "💑 Qadın-kişi münasibətləri",
     "Qadın və kişi münasibətləri, ailə harmoniyası, ailədə bərəkət"),
    ("energy",   "🌀 Çakra, aura, enerji",
     "Çakralar, aura və enerji"),
    ("peace",    "🕊 Daxili rahatlıq",
     "Daxili rahatlıq və mənəvi inkişaf"),
    ("psych",    "🧠 Psixologiya və hisslər",
     "İnsan psixologiyası və hisslər"),
    ("relation", "🤝 Münasibətlər",
     "Münasibətlər"),
    ("subcon",   "🌊 Şüuraltı",
     "Şüuraltı"),
    ("tantra",   "🧘 Tantra yoqa",
     "Tantra yoqa"),
    ("breath",   "🌬 Nəfəs texnikaları",
     "Nəfəs texnikaları"),
    ("intuit",   "👁 İntuisiya, bəsirət",
     "İntuisiya, altıncı hiss və bəsirət"),
    ("selfsug",  "🗣 Özünütəlqin",
     "Özünütəlqin"),
    ("grat",     "🙏 Şükür, yüksək vibrasiya",
     "Şükür və yüksək vibrasiya"),
    ("awaken",   "✨ Ruhani oyanış",
     "Ruhani oyanış və aydınlanma"),
    ("abund",    "🌾 Bolluq və bərəkət",
     "Bolluq və bərəkət enerjisi"),
    ("love",     "❤️ Sevgi enerjisi",
     "Sevgi enerjisi"),
    ("release",  "🍂 Keçmişi buraxmaq",
     "Keçmişi buraxmaq və enerjini yeniləmək"),
    ("nature",   "🌿 Təbiətlə balans",
     "Təbiətlə enerji balansı"),
]
TOPIC_CHOICES = {key: topic for key, _label, topic in TOPIC_MENU}

# Gündəlik paket: 2 ümumi + 2 enerji statı (sonda 1 rusca versiya).
# Ümumi 2 stat: GENERAL_TOPIC_ROTATION-dan NÖVBƏ ilə (16-cı mövzudan 1-ciyə doğru,
# hər gün növbəti 2 mövzu; siyahı bitəndə əvvəldən başlayır). Bir gündə 2 ümumi
# stat heç vaxt eyni mövzuda olmur.
# Enerji 2 stat: biri hər gün 7 çakradan növbətisinə həsr olunur (CHAKRAS),
# digəri ENERGY_TOPIC_ROTATION-dakı 3 mövzunu növbə ilə gəzir.
# Növbə sayğacları bazadakı state-də saxlanılır: general_idx, energy_idx, chakra_idx.
GENERAL_TOPIC_ROTATION = [
    "Təbiətlə enerji balansı",                                     # 16
    "Keçmişi buraxmaq və enerjini yeniləmək",                      # 15
    "Sevgi enerjisi",                                              # 14
    "Bolluq və bərəkət enerjisi",                                  # 13
    "Ruhani oyanış və aydınlanma",                                 # 12
    "Nəfəs texnikaları",                                           # 8
    "Tantra yoqa",                                                 # 7
    "Şüuraltı",                                                    # 6
    "Münasibətlər",                                                # 5
    "İnsan psixologiyası və hisslər",                              # 4
    "Daxili rahatlıq və mənəvi inkişaf",                           # 3
    "Qadın və kişi münasibətləri, ailə harmoniyası, ailədə bərəkət",  # 1
]
# "Çakralar, aura və enerji" burada YOXDUR — çakra mövzusunu ayrıca çakra postu örtür.
ENERGY_TOPIC_ROTATION = [
    "İntuisiya, altıncı hiss və bəsirət",
    "Özünütəlqin",
    "Şükür və yüksək vibrasiya",
]
GENERAL_PER_DAY = 2
ENERGY_PER_DAY = 2
DAILY_POST_COUNT = GENERAL_PER_DAY + ENERGY_PER_DAY


def _rotate(pool: list[str], state_key: str, count: int) -> list[str]:
    """pool-dan növbəti `count` mövzunu qaytarır və sayğacı irəli çəkir."""
    idx = int(db.get_state(state_key, "0")) % len(pool)
    picked = [pool[(idx + k) % len(pool)] for k in range(count)]
    db.set_state(state_key, str((idx + count) % len(pool)))
    return picked


def _pick_daily_topics() -> list[str]:
    """Günün 4 mövzusu: 2 ümumi (növbə ilə) + 2 enerji.

    Enerji mövzularından biri növbəti çakra postu üçün yer tutur (mətn
    _make_slot-da CHAKRAS-dan gəlir), digəri 4 enerji mövzusundan
    növbətisidir (3 mövzu). Çakra postunun yeri hər gün 3-cü/4-cü olaraq dəyişir.
    """
    general = _rotate(GENERAL_TOPIC_ROTATION, "general_idx", GENERAL_PER_DAY)
    energy = _rotate(ENERGY_TOPIC_ROTATION, "energy_idx", 1)
    chakra_idx = int(db.get_state("chakra_idx", "0"))
    chakra_slot = ["<çakra>"]
    if chakra_idx % 2 == 0:
        return general + chakra_slot + energy   # çakra 3-cü
    return general + energy + chakra_slot       # çakra 4-cü


# 7 çakra — gün-gün növbə ilə fırlanır (növbə bazadakı state-də saxlanılır)
CHAKRAS = [
    ("Kök çakra (Muladhara)",
     "onurğanın dibində; təhlükəsizlik, torpağa bağlılıq, sabitlik, yaşam gücü"),
    ("Sakral çakra (Svadhistana)",
     "göbəkdən bir az aşağıda; həzz, yaradıcılıq, duyğuların sərbəst axını"),
    ("Günəş kəbəsi çakrası (Manipura)",
     "qarın nahiyəsində; iradə, özünəinam, daxili güc və qərarlılıq"),
    ("Ürək çakrası (Anahata)",
     "sinənin ortasında; sevgi, mərhəmət, bağışlama, qəbul etmə"),
    ("Boğaz çakrası (Vişuddha)",
     "boğazda; özünüifadə, həqiqəti demək, daxili səsə sədaqət"),
    ("Üçüncü göz çakrası (Acna)",
     "qaşların arasında; intuisiya, aydın görmə, daxili müdriklik"),
    ("Tac çakrası (Sahasrara)",
     "başın təpəsində; kainatla bağlılıq, mənəvi oyanış, bütövlük"),
]


def _is_admin(update: Update) -> bool:
    return update.effective_user is not None and \
        update.effective_user.id in config.TELEGRAM_ADMIN_IDS


def _topic_keyboard(lang: str, template: str | None = None) -> InlineKeyboardMarkup:
    """Şablon əvvəlcədən seçilibsə, açarı həmin menyunun düymələrində saxla."""
    def callback(key: str) -> str:
        return f"tplaz2:{key}:{template}" if template else f"new{lang}:{key}"

    buttons = [InlineKeyboardButton(label, callback_data=callback(key))
               for key, label, _topic in TOPIC_MENU]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton("🎲 AI özü seçsin",
                                      callback_data=callback("auto"))])
    if template:
        rows.append([InlineKeyboardButton("⬅️ Şablonlara qayıt", callback_data="pick2:list")])
    return InlineKeyboardMarkup(rows)


def _template_keyboard(prefix: str) -> InlineKeyboardMarkup:
    """Əl ilə seçimdə avtomatik növbə düyməsini göstərmə."""
    buttons = [InlineKeyboardButton(label, callback_data=f"{prefix}:{key}")
               for key, label in TEMPLATE_LABELS.items()]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    if prefix != "pick2":
        rows.insert(0, [InlineKeyboardButton(f"🔁 Növbə ilə ({len(buttons)} şablon)",
                                             callback_data=f"{prefix}:auto")])
    return InlineKeyboardMarkup(rows)


def _keyboard(post_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Təsdiq", callback_data=f"approve:{post_id}"),
            InlineKeyboardButton("🔄 Yenidən", callback_data=f"regen:{post_id}"),
            InlineKeyboardButton("🗑 Sil", callback_data=f"delete:{post_id}"),
        ],
        [
            InlineKeyboardButton("➕ Əlavə yarat", callback_data=f"extra:{post_id}"),
        ],
    ])


def _save_post(content: brain.PostContent, template: str) -> int:
    """Postu şəkilə çevirib bazaya yazır (bloklayıcı)."""
    image_path = imager.render_post_image(content.quote, template=template)
    return db.add_post(
        idea=content.idea,
        caption=content.caption,
        hashtags="",
        image_headline=content.quote,
        image_subtext=template,
        image_path=image_path,
    )


def _create_post(topic: str | None = None,
                 avoid_ideas: list[str] | None = None) -> int:
    content = brain.generate_post(topic, avoid_ideas)
    return _save_post(content, template=_next_az_template())


async def _notify_model_switch(bot: Bot, chat_id: int):
    """AI modeli ehtiyat modelə keçibsə, bir dəfə məlumat verir."""
    global _notified_model
    if config.AI_PROVIDER != "gemini":
        return
    used = brain.last_used_model
    primary = config.GEMINI_MODELS[0] if config.GEMINI_MODELS else None
    if used and primary and used != primary:
        if used != _notified_model:
            _notified_model = used
            await bot.send_message(
                chat_id,
                f"ℹ️ {primary} modeli hazırda əlçatan deyil (limit dolub və ya "
                f"yüklüdür) — postlar indi {used} ilə hazırlanır.")
    else:
        _notified_model = None  # əsas model yenidən işləyir


def _model_info_line() -> str | None:
    """Şəklin altına yazılacaq qısa texniki məlumat: model + limit vəziyyəti."""
    model = brain.last_used_model
    if not model:
        return None
    used = db.usage_today(model)
    limit = brain.get_limit(model)
    if limit:
        return f"🧠 {model} · bu gün: {used}/{limit} · qalan: {max(limit - used, 0)}"
    return f"🧠 {model} · bu gün: {used} sorğu"


async def _send_post(bot: Bot, chat_id: int, post_id: int, prefix: str = ""):
    post = db.get_post(post_id)
    with open(post["image_path"], "rb") as photo:
        await bot.send_photo(
            chat_id=chat_id,
            photo=photo,
            caption=_model_info_line(),
            reply_markup=_keyboard(post_id),
        )


# ---- Günün paketi --------------------------------------------------------
# Paket plan kimi saxlanılır: hansı 5 post lazımdır və hansı artıq göndərilib.
# Gündəlik (avtomatik) paketin planı bazadadır (state: daily_batch), ona görə
# şəbəkə kəsilsə və ya bot yenidən başlasa, yalnız ÇATMAYAN postlar tamamlanır.
DAILY_STATE_KEY = "daily_batch"
BATCH_RETRY_PAUSES = (120,)      # paket daxilində əlavə keçiddən əvvəl (san)
WATCHDOG_INTERVAL = 600          # yarımçıq gündəlik paketi yoxlama aralığı (san)

_batch_lock = asyncio.Lock()     # eyni anda yalnız bir paket hazırlanır


def _new_batch_plan() -> dict:
    """Yeni paketin planı: 2 ümumi + 2 enerji statı (AZ) + 1 rusca versiya.

    Ümumi statlar GENERAL_TOPIC_ROTATION-dan, enerji statı ENERGY_TOPIC_ROTATION-dan
    növbə ilə seçilir (bax _pick_daily_topics). Enerji postlarından biri
    (gah 3-cü, gah 4-cü) hər gün 7 çakradan növbətisinə həsr olunur —
    statında "çakra" sözü mütləq keçir.

    Şablon soruşulmur: günün bütün AZ statları eyni şablondadır, gün-gün
    AZ_TEMPLATE_ROTATION üzrə. Rusca stat ru1 ↔ ru2 gün-gün növbəsi ilə.
    """
    topics = _pick_daily_topics()
    chakra_idx = int(db.get_state("chakra_idx", "0"))
    chakra_pos = GENERAL_PER_DAY + chakra_idx % 2  # gah 3-cü, gah 4-cü
    slots = [
        {"kind": "chakra", "idx": chakra_idx} if i == chakra_pos
        else {"kind": "az", "topic": topic}
        for i, topic in enumerate(topics)
    ]
    slots.append({"kind": "ru"})
    db.set_state("chakra_idx", str(chakra_idx + 1))
    return {
        "az_tpl": _next_daily_template(),
        "ru_tpl": _next_daily_ru_template(),
        "slots": slots,
    }


def _sent_count(plan: dict) -> int:
    return sum(1 for s in plan["slots"] if s.get("sent"))


def _is_complete(plan: dict) -> bool:
    return _sent_count(plan) == len(plan["slots"])


def _slot_ready(slot: dict) -> bool:
    """Post artıq hazırlanıb, sadəcə göndərilməyib?"""
    post = db.get_post(slot["post_id"]) if slot.get("post_id") else None
    return bool(post and post["image_path"] and Path(post["image_path"]).exists())


async def _make_slot(plan: dict, slot: dict):
    """Bir postun mətnini və şəklini hazırlayıb slot-a yazır."""
    done = [s for s in plan["slots"] if s.get("quote") and s["kind"] != "ru"]
    ideas = [s["idea"] for s in done] or None
    if slot["kind"] == "ru":
        if not done:
            raise RuntimeError("Rusca versiya üçün hələ AZ statı yoxdur")
        content = await asyncio.to_thread(
            brain.make_russian_version, [s["quote"] for s in done])
        template = plan["ru_tpl"]
    elif slot["kind"] == "chakra":
        name, hint = CHAKRAS[slot["idx"] % len(CHAKRAS)]
        content = await asyncio.to_thread(
            brain.generate_chakra_post, name, hint, ideas)
        template = plan["az_tpl"]
    else:
        content = await asyncio.to_thread(brain.generate_post, slot["topic"], ideas)
        template = plan["az_tpl"]
    slot["post_id"] = await asyncio.to_thread(_save_post, content, template)
    slot["idea"], slot["quote"] = content.idea, content.quote


async def _try_send(bot: Bot, chat_id: int, text: str) -> bool:
    """Məlumat mesajı göndərir; alınmasa paketi dayandırmır."""
    try:
        await bot.send_message(chat_id, text)
        return True
    except TelegramError as e:
        logger.warning("Mesaj göndərilmədi (%s): %s", e, text[:60])
        return False


async def _run_batch(bot: Bot, chat_id: int, plan: dict, save=lambda: None):
    """Plandakı çatmayan postları hazırlayıb göndərir.

    save() hər addımdan sonra çağırılır ki, plan bazada aktual qalsın.
    """
    total = len(plan["slots"])
    if not plan.get("announced"):
        plan["announced"] = await _try_send(
            bot, chat_id,
            f"🌅 Günün {total} postu hazırlanır, bir neçə dəqiqə çəkə bilər...\n"
            f"🖼 şablon: {TEMPLATE_LABELS[plan['az_tpl']]}, rusca: {plan['ru_tpl']}")
        save()

    for pause in (0, *BATCH_RETRY_PAUSES):
        if pause:
            logger.warning("Paketdə %s/%s post hazırdır, qalanı üçün %s san sonra "
                           "yenidən cəhd", _sent_count(plan), total, pause)
            await asyncio.sleep(pause)
        for i, slot in enumerate(plan["slots"], start=1):
            if slot.get("sent"):
                continue
            try:
                if not _slot_ready(slot):
                    await _make_slot(plan, slot)
                    save()
                await _send_post(bot, chat_id, slot["post_id"])
                slot["sent"] = True
                save()
            except Exception:
                logger.exception("Paketdəki post %s/%s alınmadı", i, total)
                continue
            try:
                await _notify_model_switch(bot, chat_id)
            except TelegramError:
                logger.warning("Model keçidi bildirişi göndərilmədi")
        if _is_complete(plan):
            break


async def _run_daily(bot: Bot):
    """Bugünkü avtomatik paketi başladır və ya qaldığı yerdən davam etdirir."""
    if _batch_lock.locked():
        return  # paket onsuz da hazırlanır
    async with _batch_lock:
        # Gündəlik paket birinci (əsas) adminə göndərilir
        chat_id = config.TELEGRAM_ADMIN_IDS[0]
        plan = _load_daily_plan()
        if plan is None:
            plan = {"date": _local_now().date().isoformat(), **_new_batch_plan()}

        def save():
            db.set_state(DAILY_STATE_KEY, json.dumps(plan, ensure_ascii=False))

        save()
        if not _is_complete(plan):
            await _run_batch(bot, chat_id, plan, save)

        total, done = len(plan["slots"]), _sent_count(plan)
        if done == total:
            if not plan.get("closed"):
                plan["closed"] = await _try_send(
                    bot, chat_id, f"✨ Hazırdır! {done}/{total} post təsdiqini gözləyir.")
        elif not plan.get("partial_notified"):
            plan["partial_notified"] = await _try_send(
                bot, chat_id,
                f"⏳ {done}/{total} post hazırdır. Qalanı şəbəkə və ya Gemini xətasına "
                f"görə alınmadı — hər {WATCHDOG_INTERVAL // 60} dəqiqədən bir özüm "
                "yenidən cəhd edəcəyəm.")
        save()


def _local_now() -> datetime.datetime:
    return datetime.datetime.now(ZoneInfo(config.TIMEZONE))


def _daily_time() -> datetime.time:
    hour, minute = (int(x) for x in config.DAILY_POST_TIME.split(":"))
    return datetime.time(hour, minute, tzinfo=ZoneInfo(config.TIMEZONE))


def _load_daily_plan() -> dict | None:
    """Bazadakı plan bugünküdürsə onu, deyilsə None qaytarır."""
    raw = db.get_state(DAILY_STATE_KEY)
    plan = json.loads(raw) if raw else None
    if plan and plan.get("date") == _local_now().date().isoformat():
        return plan
    return None


async def daily_job(context: ContextTypes.DEFAULT_TYPE):
    await _run_daily(context.bot)


async def daily_watchdog(context: ContextTypes.DEFAULT_TYPE):
    """Gündəlik paket buraxılıbsa və ya yarımçıqdırsa, onu tamamlayır.

    Bot səhər vaxtı bağlı olubsa (server yenidən başlayıb və s.) paket itmir.
    """
    now = _local_now()
    start = datetime.datetime.combine(now.date(), _daily_time())
    if now < start:
        return
    plan = _load_daily_plan()
    if plan and plan.get("closed"):
        return
    if now <= start + datetime.timedelta(hours=config.DAILY_CATCHUP_HOURS):
        await _run_daily(context.bot)
    elif plan and not _batch_lock.locked():
        # Vaxt pəncərəsi bitdi — səssiz qalmaq olmaz
        done, total = _sent_count(plan), len(plan["slots"])
        plan["closed"] = await _try_send(
            context.bot, config.TELEGRAM_ADMIN_IDS[0],
            f"⚠️ Bu gün {done}/{total} post alındı, qalanı mümkün olmadı. "
            "Əl ilə yaratmaq üçün /yeni və ya /rusca yaz.")
        db.set_state(DAILY_STATE_KEY, json.dumps(plan, ensure_ascii=False))


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        await update.message.reply_text("Bu bot şəxsi istifadə üçündür.")
        return
    await update.message.reply_text(
        "Salam! Mən sənin SMM köməkçinəm. 🤖\n\n"
        "/yeni [mövzu] — yeni stat postu yarat (AZ, şablon seçimi ilə)\n"
        "/sablon — əvvəlcə şablonu, sonra mövzunu seç\n"
        "/rusca [mövzu] — rus dilində stat postu yarat 🇷🇺\n"
        "/gundelik — günün paketini indi hazırla (4 AZ + 1 RU, şablon hər gün dəyişir)\n"
        "/siyahi — son postlara bax\n\n"
        f"Hər gün saat {config.DAILY_POST_TIME}-da avtomatik günün paketini "
        "hazırlayacağam.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🖼 Şablonu özüm seçim", callback_data="pick2:list")]
        ]),
    )


async def _generate_and_send(bot: Bot, chat_id: int, note_msg,
                             topic: str | None, lang: str,
                             template: str | None = None):
    """Verilən dildə/mövzuda post yaradıb göndərir; note_msg silinir.

    template: AZ üçün şablon açarı; None olsa növbə ilə.
    Rusca post ru1 ↔ ru2 növbəsi ilə yaradılır.
    """
    try:
        if lang == "ru":
            content = await asyncio.to_thread(
                brain.generate_russian_post, topic)
            tpl = _next_ru_template()
        else:
            content = await asyncio.to_thread(brain.generate_post, topic)
            tpl = template or _next_az_template()
        post_id = await asyncio.to_thread(_save_post, content, tpl)
    except Exception:
        logger.exception("Post yaradıla bilmədi (%s)", lang)
        await note_msg.edit_text("⚠️ Xəta baş verdi. Bir az sonra yenidən cəhd et.")
        return
    await note_msg.delete()
    await _send_post(bot, chat_id, post_id)
    await _notify_model_switch(bot, chat_id)


async def cmd_rusca(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    if context.args:
        topic = " ".join(context.args)
        msg = await update.message.reply_text(
            "🧠🇷🇺 Rusca stat hazırlanır, bir az gözlə...")
        await _generate_and_send(
            context.bot, update.effective_chat.id, msg, topic, "ru")
        return
    await update.message.reply_text(
        "🇷🇺 Rusca post üçün mövzunu seç:", reply_markup=_topic_keyboard("ru"))


async def cmd_yeni(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    if context.args:
        # Sərbəst yazılmış mövzu callback-ə sığmaya bilər — user_data-da saxlanılır
        context.user_data["custom_topic"] = " ".join(context.args)
        await update.message.reply_text(
            f"🖼 «{context.user_data['custom_topic']}» üçün şablonu seç:",
            reply_markup=_template_keyboard("tplaz2:custom"))
        return
    await update.message.reply_text(
        "📝 Yeni post üçün mövzunu seç:", reply_markup=_topic_keyboard("az"))


async def cmd_sablon(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    await update.message.reply_text(TEMPLATE_PROMPT, reply_markup=_template_keyboard("pick2"))


async def cmd_gundelik(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    if _batch_lock.locked():
        await update.message.reply_text("⏳ Paket artıq hazırlanır, bir az gözlə...")
        return
    async with _batch_lock:
        plan = _new_batch_plan()
        await _run_batch(context.bot, update.effective_chat.id, plan)
        done, total = _sent_count(plan), len(plan["slots"])
        await _try_send(
            context.bot, update.effective_chat.id,
            f"✨ Hazırdır! {done}/{total} post təsdiqini gözləyir." if done == total
            else f"⚠️ {done}/{total} post alındı. Qalanı üçün /yeni və ya /rusca yaz.")


async def cmd_siyahi(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    posts = db.list_posts(limit=10)
    if not posts:
        await update.message.reply_text("Hələ heç bir post yoxdur. /yeni yaz!")
        return
    lines = [
        f"#{p['id']} {STATUS_LABELS.get(p['status'], p['status'])} — {p['idea'][:60]}"
        for p in posts
    ]
    await update.message.reply_text("\n".join(lines))


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not _is_admin(update):
        return

    action, payload = query.data.split(":", 1)

    # Köhnə menyudakı nömrə artıq başqa dizaynı göstərə bilər.
    if action in ("pick", "tplaz"):
        await query.message.edit_text(
            "Şablonlar yenilənib. " + TEMPLATE_PROMPT,
            reply_markup=_template_keyboard("pick2"))
        return

    if action == "pick2":
        if payload == "list":
            await query.message.edit_text(TEMPLATE_PROMPT, reply_markup=_template_keyboard("pick2"))
        elif payload in TEMPLATE_LABELS:
            await query.message.edit_text(
                f"{TEMPLATE_LABELS[payload]}\nStat üçün mövzunu seç.",
                reply_markup=_topic_keyboard("az", template=payload))
        else:
            await query.message.edit_text("Şablon tapılmadı. /sablon ilə yenidən seç.")
        return

    # /yeni menyusu, 1-ci addım: mövzu seçildi → şablon soruşulur
    if action == "newaz":
        label = next((lbl for key, lbl, _t in TOPIC_MENU if key == payload),
                     "🎲 AI özü seçsin")
        await query.message.edit_text(
            f"🖼 {label}\nŞablonu seç:",
            reply_markup=_template_keyboard(f"tplaz2:{payload}"))
        return

    # /yeni və /sablon eyni seçimlə post yaradır.
    if action == "tplaz2":
        topic_key, _, tpl = payload.partition(":")
        if tpl != "auto" and tpl not in TEMPLATE_LABELS:
            await query.message.edit_text("Şablon tapılmadı. /sablon ilə yenidən seç.")
            return
        if topic_key == "custom":
            topic = context.user_data.get("custom_topic")
        else:
            topic = TOPIC_CHOICES.get(topic_key)  # "auto" üçün None qalır
        template = None if tpl == "auto" else tpl
        note = await query.message.edit_text("🧠 Stat hazırlanır, bir az gözlə...")
        await _generate_and_send(
            context.bot, query.message.chat_id, note, topic, "az", template)
        return

    # /rusca menyusu: mövzu seçildi → ru1/ru2 növbəsi ilə post hazırlanır
    if action == "newru":
        topic = TOPIC_CHOICES.get(payload)  # "auto" üçün None qalır
        note = await query.message.edit_text(
            "🧠 🇷🇺 Stat hazırlanır, bir az gözlə...")
        await _generate_and_send(
            context.bot, query.message.chat_id, note, topic, "ru")
        return

    post_id = int(payload)

    if action == "approve":
        db.set_status(post_id, "approved")
        await query.edit_message_caption(caption="✅ Təsdiqləndi")
    elif action in ("delete", "reject"):
        old = db.delete_post(post_id)
        if old and old.get("image_path"):
            try:
                Path(old["image_path"]).unlink(missing_ok=True)
            except OSError:
                logger.warning("Şəkil silinə bilmədi: %s", old["image_path"])
        await query.message.delete()
    elif action == "extra":
        # Mövcud post toxunulmaz qalır, eyni mövzuda əlavə yeni stat yaranır
        old = db.get_post(post_id)
        note = await query.message.reply_text(
            f"➕ Post #{post_id} mövzusunda əlavə stat hazırlanır...")
        try:
            content = await asyncio.to_thread(
                brain.generate_post, old["idea"], [old["image_headline"]])
            template = _resolve_template(old["image_subtext"])
            if _is_ru_template(template):
                content = await asyncio.to_thread(
                    brain.make_russian_version, [content.quote])
            new_id = await asyncio.to_thread(_save_post, content, template)
        except Exception:
            logger.exception("Əlavə post yaradıla bilmədi")
            await note.edit_text("⚠️ Xəta baş verdi, yenidən cəhd et.")
            return
        await note.delete()
        await _send_post(context.bot, query.message.chat_id, new_id, prefix="➕ ")
        await _notify_model_switch(context.bot, query.message.chat_id)
    elif action == "regen":
        db.set_status(post_id, "rejected")
        old = db.get_post(post_id)
        await query.edit_message_caption(
            caption=f"🔄 Post #{post_id} yenidən hazırlanır...")
        try:
            # Eyni mövzuda, amma köhnə statdan fərqli yeni stat
            content = await asyncio.to_thread(
                brain.generate_post, old["idea"], [old["image_headline"]])
            template = _resolve_template(old["image_subtext"])
            if _is_ru_template(template):
                content = await asyncio.to_thread(
                    brain.make_russian_version, [content.quote])
            new_id = await asyncio.to_thread(_save_post, content, template)
        except Exception:
            logger.exception("Post yenidən yaradıla bilmədi")
            await query.message.reply_text("⚠️ Xəta baş verdi, yenidən cəhd et.")
            return
        await _send_post(context.bot, query.message.chat_id, new_id, prefix="🔄 ")
        await _notify_model_switch(context.bot, query.message.chat_id)


async def _post_init(app: Application):
    """Telegram-dakı əmr menyusunu yeniləyir."""
    try:
        await app.bot.set_my_commands([
            BotCommand("yeni", "Yeni AZ stat postu (mövzu + şablon seçimi)"),
            BotCommand("sablon", "Şablonu əl ilə seç və stat yarat"),
            BotCommand("rusca", "Rusca stat postu (mövzu seçimi ilə) 🇷🇺"),
            BotCommand("gundelik", "Günün paketi: 4 AZ + 1 RU"),
            BotCommand("siyahi", "Son postlar və statusları"),
        ])
    except TelegramError as e:
        logger.warning("Əmr menyusu yenilənmədi: %s", e)  # botun işinə mane olmur


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    """Tutulmamış xətalar: loga yazır, istifadəçi əməliyyatıdırsa xəbər verir."""
    err = context.error
    if not isinstance(update, Update):
        if isinstance(err, NetworkError):
            # getUpdates-in anlıq qırılması — kitabxana özü yenidən qoşulur
            logger.warning("Telegram bağlantısı qırıldı, yenidən qoşulur: %s", err)
        else:
            logger.error("Gözlənilməz xəta", exc_info=err)
        return
    logger.error("Əmr/düymə icra olunmadı", exc_info=err)
    if _is_admin(update) and update.effective_chat:
        await _try_send(context.bot, update.effective_chat.id,
                        "⚠️ Əməliyyat alınmadı, yenidən cəhd et.")


def build_app() -> Application:
    # Şəkillər ~1 MB-dır. Standart limitlər (write 5 san, media 20 san)
    # yavaş şəbəkədə çatmır və "TimedOut" xətası verir — genişləndirilib.
    request = RetryingRequest(
        connection_pool_size=256,
        connect_timeout=30,
        read_timeout=60,
        write_timeout=30,
        pool_timeout=30,
        media_write_timeout=180,
    )
    app = (
        Application.builder()
        .token(config.TELEGRAM_BOT_TOKEN)
        .request(request)
        .post_init(_post_init)
        .build()
    )
    # block=False: post hazırlanarkən (dəqiqələrlə çəkə bilər) bot digər
    # düymə və əmrlərə də cavab verməyə davam edir.
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("yeni", cmd_yeni, block=False))
    app.add_handler(CommandHandler("sablon", cmd_sablon))
    app.add_handler(CommandHandler("rusca", cmd_rusca, block=False))
    app.add_handler(CommandHandler("gundelik", cmd_gundelik, block=False))
    app.add_handler(CommandHandler("siyahi", cmd_siyahi))
    app.add_handler(CallbackQueryHandler(on_button, block=False))
    app.add_error_handler(_on_error)

    # misfire_grace_time: server həmin saniyə məşğul olsa da iş buraxılmasın
    # (standart 1 saniyədir — gecikən iş tamam atılırdı).
    app.job_queue.run_daily(
        daily_job,
        time=_daily_time(),
        name="daily_posts",
        job_kwargs={"misfire_grace_time": 3600, "coalesce": True},
    )
    app.job_queue.run_repeating(
        daily_watchdog,
        interval=WATCHDOG_INTERVAL,
        first=60,
        name="daily_watchdog",
        job_kwargs={"misfire_grace_time": 300, "coalesce": True},
    )
    return app

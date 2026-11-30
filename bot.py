import os
import re
import time
import logging
import subprocess
import threading
import requests
import yt_dlp
from flask import Flask, jsonify
from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

# إعداد السجلات
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# =========================
# إعداد التوكنات والمجلدات
# =========================
# ضع BOT_TOKEN في متغيرات البيئة على الاستضافة المجانية (أو استبدل القيمة الافتراضية للتجربة)
BOT_TOKEN = os.environ.get("9017293303:AAE3Rh4zQRBmir029OSiQiNcU9PD5LEeEkI", "PUT_YOUR_TELEGRAM_BOT_TOKEN_HERE")
# اختياري: ضع ADMIN_ID (رقم حسابك في تيليجرام) لقصر استخدام البوت عليك فقط
ADMIN_ID = os.environ.get("ADMIN_ID")

DOWNLOAD_DIR = "downloads"
COVERS_DIR = "covers"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)
os.makedirs(COVERS_DIR, exist_ok=True)

# حالات المحادثة
ASK_URL, ASK_SERIES, ASK_EPISODE, ASK_COVER = range(4)

# =========================
# سيرفر خفيف لإبقاء البوت نشطاً (/ping)
# =========================
web_app = Flask(__name__)


@web_app.route("/")
@web_app.route("/ping")
def ping():
    return jsonify({"status": "alive", "timestamp": int(time.time())}), 200


def run_keep_alive_server():
    port = int(os.environ.get("PORT", 8080))
    web_app.run(host="0.0.0.0", port=port, use_reloader=False)


# =========================
# دوال المعالجة والتنزيل
# =========================
def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip() or "Episode"


def is_authorized(user_id: int) -> bool:
    if not ADMIN_ID:
        return True
    return str(user_id) == str(ADMIN_ID)


def prepare_cover(cover_input: str | None, ep_str: str) -> str | None:
    if not cover_input or cover_input.strip().lower() in {"لا", "no", "skip", "-"}:
        return None

    cover_input = cover_input.strip()
    if cover_input.startswith(("http://", "https://")):
        cover_path = os.path.join(COVERS_DIR, f"cover_ep_{ep_str}.jpg")
        resp = requests.get(cover_input, timeout=25)
        resp.raise_for_status()
        with open(cover_path, "wb") as f:
            f.write(resp.content)
        return cover_path

    if os.path.exists(cover_input):
        return cover_input

    raise FileNotFoundError("رابط أو ملف الغلاف غير صالح.")


def embed_cover_and_metadata(
    input_video: str,
    output_video: str,
    cover_path: str | None,
    title: str,
    ep_str: str,
):
    cmd = ["ffmpeg", "-y", "-i", input_video]

    if cover_path:
        cmd.extend(["-i", cover_path])

    cmd.extend(["-map", "0:v?", "-map", "0:a?", "-c", "copy"])

    if cover_path:
        cmd.extend([
            "-map", "1:v:0",
            "-c:v:1", "mjpeg",
            "-disposition:v:1", "attached_pic",
        ])

    cmd.extend([
        "-metadata", f"title={title}",
        "-metadata", f"episode_sort={ep_str}",
        "-metadata", f"track={ep_str}",
        "-metadata", f"comment=Episode {ep_str}",
        output_video,
    ])

    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def download_and_package_episode(
    url: str,
    series_name: str,
    episode_num: str,
    cover_input: str | None,
) -> str:
    ep_str = f"{int(episode_num):02d}" if episode_num.isdigit() else episode_num
    safe_series = sanitize_filename(series_name)
    base_name = sanitize_filename(f"{safe_series} - EP{ep_str}")

    raw_video = os.path.join(DOWNLOAD_DIR, f"{base_name}_raw.mp4")
    final_video = os.path.join(DOWNLOAD_DIR, f"{base_name}.mp4")

    ydl_opts = {
        "outtmpl": raw_video,
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])

    cover_path = prepare_cover(cover_input, ep_str)
    embed_cover_and_metadata(
        input_video=raw_video,
        output_video=final_video,
        cover_path=cover_path,
        title=f"{safe_series} - الحلقة {ep_str}",
        ep_str=ep_str,
    )

    if os.path.exists(raw_video):
        os.remove(raw_video)

    if cover_path and cover_path.startswith(COVERS_DIR) and os.path.exists(cover_path):
        os.remove(cover_path)

    return final_video


# =========================
# أوامر ومحاورات البوت
# =========================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        await update.message.reply_text("عذراً، هذا البوت خاص.")
        return ConversationHandler.END

    await update.message.reply_text(
        "أهلاً بك! أرسل الآن **رابط الحلقة المباشر** (`mp4` أو `m3u8`):\n"
        "أو أرسل /cancel للإلغاء."
    )
    return ASK_URL


async def receive_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = (update.message.text or "").strip()
    if not url.startswith(("http://", "https://")):
        await update.message.reply_text("يرجى إرسال رابط صحيح يبدأ بـ http:// أو https://")
        return ASK_URL

    context.user_data["url"] = url
    await update.message.reply_text("اكتب **اسم العمل / المسلسل** (مثال: ون بيس):")
    return ASK_SERIES


async def receive_series(update: Update, context: ContextTypes.DEFAULT_TYPE):
    series = (update.message.text or "").strip()
    if not series:
        await update.message.reply_text("يرجى كتابة اسم العمل:")
        return ASK_SERIES

    context.user_data["series"] = series
    await update.message.reply_text("اكتب **رقم الحلقة** (مثال: 12):")
    return ASK_EPISODE


async def receive_episode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    episode = (update.message.text or "").strip()
    if not episode:
        await update.message.reply_text("يرجى كتابة رقم الحلقة:")
        return ASK_EPISODE

    context.user_data["episode"] = episode
    await update.message.reply_text(
        "أرسل **غلاف الحلقة** (صورة مرفوعة أو رابط صورة خارجية)،\n"
        "أو اكتب `لا` للمتابعة بدون غلاف خارجي:"
    )
    return ASK_COVER


async def receive_cover(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cover_value = None

    if update.message.photo:
        photo_file = await update.message.photo[-1].get_file()
        ep_str = context.user_data.get("episode", "00")
        local_cover = os.path.join(COVERS_DIR, f"tg_cover_{ep_str}_{update.effective_user.id}.jpg")
        await photo_file.download_to_drive(local_cover)
        cover_value = local_cover
    else:
        cover_value = (update.message.text or "").strip()

    url = context.user_data["url"]
    series = context.user_data["series"]
    episode = context.user_data["episode"]

    status_msg = await update.message.reply_text("⏳ جاري تنزيل الحلقة وتجهيز الغلاف والبيانات...")

    try:
        final_path = download_and_package_episode(
            url=url,
            series_name=series,
            episode_num=episode,
            cover_input=cover_value,
        )

        await update.message.reply_video(
            video=open(final_path, "rb"),
            caption=f"{series} — الحلقة {episode}",
            supports_streaming=True,
        )
        await status_msg.edit_text("✅ تم التنزيل والإرسال بنجاح!")

        if os.path.exists(final_path):
            os.remove(final_path)

    except Exception as e:
        logger.exception("Error during episode processing")
        await status_msg.edit_text(f"❌ حدث خطأ أثناء التنزيل:\n`{e}`", parse_mode="Markdown")

    finally:
        if cover_value and str(cover_value).startswith(COVERS_DIR) and os.path.exists(cover_value):
            os.remove(cover_value)
        context.user_data.clear()

    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("تم الإلغاء. أرسل /start للبدء من جديد.")
    return ConversationHandler.END


def main():
    if not BOT_TOKEN or BOT_TOKEN == "9290361523:AAHpHGJAd673kpV2x2-yM3_L89PDrZc3ADo":
        raise ValueError("يرجى تعيين BOT_TOKEN في متغيرات البيئة قبل التشغيل.")

    # تشغيل سيرفر /ping في Thread منفصل لإبقاء الاستضافة المجانية نشطة
    threading.Thread(target=run_keep_alive_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            ASK_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_url)],
            ASK_SERIES: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_series)],
            ASK_EPISODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_episode)],
            ASK_COVER: [
                MessageHandler(
                    (filters.PHOTO | (filters.TEXT & ~filters.COMMAND)),
                    receive_cover,
                )
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(conv_handler)
    logger.info("Bot started...")
    app.run_polling()


if __name__ == "__main__":
    main()

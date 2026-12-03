"""
Live WhatsApp gateway using neonize.

Run:  python bot.py
On first run a QR code is printed in the terminal. Scan it from
WhatsApp > Settings > Linked devices > Link a device. The login is saved in
WHATSAPP_SESSION_DB, so later runs reconnect without a QR.

Each incoming private text message is routed to agent.handle_message() with the
sender's phone number as the session key, so every customer gets an isolated
chat history and cart. Handling runs in a worker pool so a slow Gemini call for
one customer does not block the others.
"""

import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv
from neonize.client import NewClient
from neonize.events import ConnectedEv, MessageEv, PairStatusEv

import agent

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("bot")

SESSION_DB = os.getenv("WHATSAPP_SESSION_DB", "whatsapp_session.sqlite3")
# Optional allow-list for testing, e.g. "201001234567,201112223334". Empty = reply to everyone.
ALLOWED_NUMBERS = {n.strip() for n in os.getenv("ALLOWED_NUMBERS", "").split(",") if n.strip()}
RESET_COMMANDS = {"/reset", "reset", "ابدأ من جديد"}

client = NewClient(SESSION_DB)
executor = ThreadPoolExecutor(max_workers=int(os.getenv("BOT_WORKERS", "8")))


def extract_text(message: MessageEv) -> str:
    """Return the text of a message (plain or extended), or '' for media/other types."""
    msg = message.Message
    if msg.conversation:
        return msg.conversation
    if msg.HasField("extendedTextMessage") and msg.extendedTextMessage.text:
        return msg.extendedTextMessage.text
    return ""


def customer_phone(message: MessageEv) -> str:
    """Phone number of the sender.

    Newer WhatsApp accounts may arrive with a privacy 'LID' address instead of a
    phone JID; in that case the phone JID is in SenderAlt. We prefer whichever
    one is on the s.whatsapp.net server so the session key is the real number.
    """
    source = message.Info.MessageSource
    for jid in (source.Sender, source.SenderAlt):
        if jid.User and jid.Server == "s.whatsapp.net":
            return jid.User
    return source.Sender.User or source.Chat.User


def to_whatsapp_format(text: str) -> str:
    """Convert stray Markdown from the model into WhatsApp formatting (**x** -> *x*, drop headers)."""
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    return text


def process(message: MessageEv, phone: str, text: str) -> None:
    try:
        if text.strip().lower() in RESET_COMMANDS:
            agent.reset_session(phone)
            client.reply_message("Chat restarted. How can I help? / تمام، نبدأ من جديد. أقدر أساعدك إزاي؟", message)
            return
        reply, calls = agent.handle_message(phone, text, return_tool_calls=True)
        logger.info("[%s] %d tool call(s): %s", phone, len(calls), " | ".join(calls) or "-")
        client.reply_message(to_whatsapp_format(reply), message)
    except Exception:
        logger.exception("Failed to process message from %s", phone)


@client.event(ConnectedEv)
def on_connected(_: NewClient, __: ConnectedEv) -> None:
    logger.info("Connected to WhatsApp. Agent is live (model: %s).", agent.MODEL_NAME)


@client.event(PairStatusEv)
def on_paired(_: NewClient, event: PairStatusEv) -> None:
    logger.info("Logged in as %s", event.ID.User)


@client.event(MessageEv)
def on_message(_: NewClient, message: MessageEv) -> None:
    source = message.Info.MessageSource
    if source.IsFromMe or source.IsGroup or source.Chat.Server == "broadcast":
        return
    text = extract_text(message)
    if not text.strip():
        return

    phone = customer_phone(message)
    if ALLOWED_NUMBERS and phone not in ALLOWED_NUMBERS:
        return

    logger.info("[%s] <- %s", phone, text)
    executor.submit(process, message, phone, text)


def main() -> None:
    agent.get_client()  # fail fast if GEMINI_API_KEY is missing
    logger.info("Starting WhatsApp bot. Scan the QR code if this is the first run.")
    client.connect()


if __name__ == "__main__":
    main()

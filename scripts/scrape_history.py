import os
import sys
import json
import re
import asyncio
from urllib.parse import urlencode
from urllib.request import urlopen
from telethon import TelegramClient
from telethon.tl.types import MessageMediaDocument, MessageMediaPhoto
from telethon import utils
from telethon.errors.rpcerrorlist import BotMethodInvalidError

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from sanitizer import get_telegram_api_credentials, redact_credentials, sanitize_text

BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN')
CHANNEL_USERNAME = int(os.environ.get('TELEGRAM_CHANNEL_ID', '-1001423595432'))
APPS_FILE = 'apps.json'

def extract_text_info(text):
    app_data = {'name': 'Unknown App', 'description': '', 'version': '', 'category': 'Apps', 'tags': []}
    
    app_data['tags'] = list(set(re.findall(r'#\w+', text)))
    
    lines = text.split('\n')
    desc_lines = []
    in_desc = False
    
    for line in lines:
        line_stripped = line.strip()
        
        if '🧩 تطبيق' in line_stripped:
            app_data['name'] = line_stripped.split('🧩 تطبيق')[-1].strip()
            app_data['category'] = 'Apps'
        elif '🎮 لعبة' in line_stripped:
            app_data['name'] = line_stripped.split('🎮 لعبة')[-1].strip()
            app_data['category'] = 'Games'
            
        elif '🧊 الإصدار' in line_stripped:
            app_data['version'] = line_stripped.split(':')[-1].strip() if ':' in line_stripped else line_stripped.replace('🧊 الإصدار', '').strip()
            if in_desc:
                desc_lines.append(line_stripped)
            
        elif 'الوصف' in line_stripped and ('⚡' in line_stripped or '⚡️' in line_stripped):
            in_desc = True
            if ':' in line_stripped:
                desc_text = line_stripped.split(':', 1)[-1].strip()
                if desc_text:
                    desc_lines.append(desc_text)
                    
        elif '༺' in line_stripped or line_stripped.startswith('للتنزيل') or 'تم التعديل' in line_stripped:
            in_desc = False
            
        elif in_desc:
            if not line_stripped.startswith('#'):
                desc_lines.append(line_stripped)
            
    app_data['name'] = sanitize_text(app_data['name'], max_len=200)
    app_data['version'] = sanitize_text(app_data['version'], max_len=64)
    app_data['description'] = redact_credentials('\n'.join(desc_lines).strip())
    return app_data


def fetch_updates(offset):
    query = urlencode({
        'offset': offset,
        'timeout': 10,
        'allowed_updates': json.dumps(['channel_post', 'edited_channel_post']),
    })
    with urlopen(f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates?{query}") as response:
        payload = json.loads(response.read().decode('utf-8'))
    return payload.get('result', [])


def scrape_from_bot_updates():
    print("Bot accounts cannot use MTProto history APIs. Falling back to Telegram Bot API updates feed...")
    apps = []
    pending_app = None
    offset = 0

    while True:
        updates = fetch_updates(offset)
        if not updates:
            break

        for update in updates:
            offset = max(offset, update.get('update_id', 0) + 1)
            message = update.get('channel_post') or update.get('edited_channel_post')
            if not message:
                continue
            if str((message.get('chat') or {}).get('id', '')) != str(CHANNEL_USERNAME):
                continue

            if 'photo' in message and ('caption' in message or 'text' in message):
                text = message.get('caption', message.get('text', ''))
                if '🧩 تطبيق' in text or '🎮 لعبة' in text:
                    pending_app = extract_text_info(text)
                    pending_app['icon_id'] = message['photo'][-1]['file_id']
                    print(f"Found info for: {pending_app['name']}")

            elif 'document' in message and pending_app and 'name' in pending_app:
                document = message['document']
                pending_app['file_id'] = document['file_id']
                pending_app['file_name'] = document.get('file_name', 'Download.apk')
                pending_app['size'] = document.get('file_size', 0)
                pending_app['id'] = str(message.get('message_id', ''))
                pending_app['date'] = message.get('forward_date', message.get('date', 0))

                apps = [a for a in apps if a.get('name', '').strip().lower() != pending_app['name'].strip().lower()]
                apps.insert(0, pending_app)
                print(f"Successfully added app: {pending_app['name']} with its APK file!")
                pending_app = None

    return apps

async def main():
    api_id, api_hash = get_telegram_api_credentials()
    # No bot token needed for User MTProto

    print("Logging into Telegram via MTProto as a User...")
    client = TelegramClient('user_session', api_id, api_hash)
    
    # We remove the bot_token parameter so it prompts the user for their phone number in the terminal
    await client.start()
    
    print(f"Scraping history from @{CHANNEL_USERNAME}...")
    
    apps = []
    pending_app = None
    
    try:
        msg_count = 0
        async for message in client.iter_messages(CHANNEL_USERNAME, reverse=True):
            msg_count += 1
            if msg_count <= 5:
                print(f"DEBUG: Found message {message.id} with media type {type(message.media)}")
                
            if isinstance(message.media, MessageMediaPhoto) and message.text:
                text = message.text
                if '🧩 تطبيق' in text or '🎮 لعبة' in text:
                    pending_app = extract_text_info(text)
                    pending_app['icon_id'] = utils.pack_bot_file_id(message.media)
                    print(f"Found info for: {pending_app['name']}")

            elif isinstance(message.media, MessageMediaDocument):
                if pending_app and 'name' in pending_app:
                    doc = message.media.document
                    pending_app['file_id'] = utils.pack_bot_file_id(message.media)

                    file_name = 'Download.apk'
                    for attr in doc.attributes:
                        if hasattr(attr, 'file_name'):
                            file_name = attr.file_name
                            break

                    pending_app['file_name'] = file_name
                    pending_app['size'] = doc.size
                    pending_app['id'] = str(message.id)
                    pending_app['chat_id'] = str(message.chat_id)
                    
                    if getattr(message, 'fwd_from', None) and getattr(message.fwd_from, 'date', None):
                        pending_app['date'] = int(message.fwd_from.date.timestamp())
                    elif getattr(message, 'date', None):
                        pending_app['date'] = int(message.date.timestamp())
                    else:
                        pending_app['date'] = 0

                    apps = [a for a in apps if a.get('name', '').strip().lower() != pending_app['name'].strip().lower()]
                    apps.insert(0, pending_app)
                    print(f"Successfully added app: {pending_app['name']} with its APK file!")
                    pending_app = None
    except BotMethodInvalidError:
        print("DEBUG: Hit BotMethodInvalidError, falling back...")
        apps = scrape_from_bot_updates()
    except Exception as e:
        print(f"DEBUG: Hit generic exception: {e}")
    finally:
        print(f"DEBUG: Processed {msg_count} total messages.")
        await client.disconnect()

    print(f"Total apps extracted: {len(apps)}")
    
    if apps:
        with open(APPS_FILE, 'w', encoding='utf-8') as f:
            json.dump(apps, f, indent=4, ensure_ascii=False)
        print("Saved all apps to apps.json!")

if __name__ == "__main__":
    asyncio.run(main())

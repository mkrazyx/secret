import re
from os import environ

id_pattern = re.compile(r'^.\d+$')
def is_enabled(value, default):
    if value.lower() in ["true", "yes", "1", "enable", "y"]:
        return True
    elif value.lower() in ["false", "no", "0", "disable", "n"]:
        return False
    else:
        return default

SESSION = environ.get('SESSION', 'Media_search')
API_ID = int(environ.get('API_ID', '1736204'))
API_HASH = environ.get('API_HASH', '890d40e0f91a4de32dec2965444b2cbe')
BOT_TOKEN = environ.get('BOT_TOKEN', '')

DATABASE_URI = environ.get('DATABASE_URI', "mongodb+srv://nora:nora@nora.g32ayec.mongodb.net/?retryWrites=true&w=majority&appName=nora")
DATABASE_NAME = environ.get('DATABASE_NAME', "nora")
COLLECTION_NAME = environ.get('COLLECTION_NAME', 'nora')

CAPTION_INDEX_CHANNEL = int(environ.get('CAPTION_INDEX_CHANNEL', '-1002299214709'))
CHANNELS = [int(ch) if id_pattern.search(ch) else ch for ch in environ.get('CHANNELS', '-1001638006524').split()]
if CAPTION_INDEX_CHANNEL not in CHANNELS:
    CHANNELS.append(CAPTION_INDEX_CHANNEL)

# Old nora PICS could be a space-separated list; the new code uses one picture.
PICS = (environ.get("PICS", "https://te.legra.ph/file/e709716b0b99ed944a533.jpg").split() or [""])[0]
FORCE = "https://telegram.me/+hJOJfFgWkmg4NzY1"
ADMINS = [int(admin) if id_pattern.search(admin) else admin for admin in environ.get('ADMINS', '1058015838').split()]
OWNER_ID = ADMINS[0]

auth_channel = environ.get('AUTH_CHANNEL', '-1001587804996')
AUTH_CHANNEL = int(auth_channel) if auth_channel and id_pattern.search(auth_channel) else None

# Falls back to nora's old SHORTLINK_* / SECOND_SHORTLINK_* env names if those are still set on the server.
SHORT1_URL = environ.get('SHORT1_URL', environ.get('SHORTLINK_URL', 'nowshort.com'))
SHORT1_API = environ.get('SHORT1_API', environ.get('SHORTLINK_API', 'c576b9cdd34ceb572a8df1f57eabf7c11efbda3a'))
SHORT2_URL = environ.get('SHORT2_URL', environ.get('SECOND_SHORTLINK_URL', 'nowshort.com'))
SHORT2_API = environ.get('SHORT2_API', environ.get('SECOND_SHORTLINK_API', 'c576b9cdd34ceb572a8df1f57eabf7c11efbda3a'))
IS_SHORTLINK = is_enabled(environ.get("IS_SHORTLINK", "True"), True)
PORT = environ.get("PORT", "8080")
CHNL_LNK = environ.get('CHNL_LNK', 'MiaFlix')
TUTORIAL = environ.get('TUTORIAL', 'MiaFlix/15')
LOG_CHANNEL = int(environ.get('LOG_CHANNEL', '-1001652564383'))
SUPPORT_CHAT = environ.get('SUPPORT_CHAT', 'apnaflixbot')

# /start buttons
PREMIUM_LINK = environ.get('PREMIUM_LINK', 'https://telegram.me/APNAFeedBot')
FREE_LINK = environ.get('FREE_LINK', 'https://t.me/miaflix')

START_TXT = """<b>🌀 Unlimited Movies, Series, Anime
🔆 New Releases Upload Same Day
♻️ 24x7 Service 📆 Daily Updates</b>"""

NO_RESULTS = """<b><i>💢 No Results For Your Search❗️

⚠️ The Reason❓[<a href="https://telegram.me/MiaFlix/18">Click Here</a>]
🌀 Please Follow Request Tips!
🔆 Request Tips ➔ [<a href="https://telegram.me/MiaFlix/17">Click Here</a>]</i></b>"""

CAPTION = '<a href="https://telegram.me/APNAFLiX"><b><i>{file_name}</i></b></a>'

LOGO = '🔆彡[ APNAFLiX ]彡🔆'
BUTTON_NAME = '🔆彡⟨ APNAFLiX ⟩彡🔆'

SPELL_CHECK_REPLY = is_enabled(environ.get("SPELL_CHECK_REPLY", "True"), True)

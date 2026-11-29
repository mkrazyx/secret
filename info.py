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

DATABASE_URI = environ.get('DATABASE_URI', "")
DATABASE_NAME = environ.get('DATABASE_NAME', "heroflix")
COLLECTION_NAME = environ.get('COLLECTION_NAME', 'heroflix')

CAPTION_INDEX_CHANNEL = int(environ.get('CAPTION_INDEX_CHANNEL', '-1002299214709'))
CHANNELS = list(dict.fromkeys(
    [int(ch) if id_pattern.search(ch) else ch for ch in environ.get('CHANNELS', '-1001638006524').split()]
    + [CAPTION_INDEX_CHANNEL]
))

PICS = environ.get("PICS", "https://imgur.com/37TUeot")
FORCE = "https://telegram.me/+W6BkAHSGGME3OGY1"
OWNER = int(environ.get('OWNER', '1058015838'))
premium_log = environ.get('PREMIUM_LOG', '-1003911194697')
PREMIUM_LOG = int(premium_log) if premium_log else None

auth_channel = environ.get('AUTH_CHANNEL', '-1002048881772')
AUTH_CHANNEL = int(auth_channel) if auth_channel and id_pattern.search(auth_channel) else None

PORT = int(environ.get("PORT", "8080"))
CHNL_LNK = environ.get('CHNL_LNK', 'HEROFLiX')
premium_group = environ.get('PREMIUM_GROUP_ID', '-1003982795858')
PREMIUM_GROUP_ID = int(premium_group) if premium_group else None
PREMIUM_PERMANENT_LINK = environ.get('PREMIUM_PERMANENT_LINK', 'https://t.me/+n0ENmAyL2l0wZmQ1')
PREMIUM_UPI_ID = environ.get('PREMIUM_UPI_ID', 'karthik.slice@ibl')
PREMIUM_QR = environ.get('PREMIUM_QR', 'https://imgur.com/2dzYsbY')
PROTECT_CONTENT = is_enabled(environ.get("PROTECT_CONTENT", "False"), False)
SPELL_CHECK_REPLY = is_enabled(environ.get("SPELL_CHECK_REPLY", "True"), True)

START_TXT = """<b>🌀 Unlimited Movies, Series, Anime
🔆 New Releases Upload Every Day
♻️ 24 x 7 Service 📆 Daily Updates
🔗 No Ads or Links 🗃 Direct Files</b>"""

NO_RESULTS = """<b><i>💢 No Results For Your Search❗️

⚠️ The Reason❓[<a href="https://telegram.me/HeroFlixx/3">Click Here</a>]
🌀 Please Follow Request Tips!
🔆 Request Tips ➔ [<a href="https://telegram.me/HeroFlixx/2">Click Here</a>]</i></b>"""

CAPTION = '<a href="https://telegram.me/HeroFlix"><b>{file_name}</b></a>'

LOGO = '🔆彡[ HEROFLiX ]彡🔆'

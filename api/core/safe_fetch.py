"""جالب واحد لكل رابط بييجي من برّا.

السكرابر بياخد روابط من المستخدم (أونبوردنغ كوسوت) ومن إيجنت OneShare —
والإيجنت بيقرا محادثات إنبوكس، فالرابط ممكن يكون أصله نصّ زبون. يعني جلب
على السيرفر بعنوان ما حدا منّا اختاره: SSRF بالتعريف.

وخطورته هون إنه **مش أعمى**: النصّ المقروء بينحطّ ببرومبت الـAI والمسوّدة
بترجع للمنادي، فالرابط الداخلي بينقرا ومحتواه بيطلع. وحتى لما الجلب يفشل،
نصّ الخطأ الراجع بيصير أوراكل.

فهاد الملف هو الباب الوحيد، وبيحمل أربع ضمانات:

١. **سماح مش منع.** العنوان بيمرق بس إذا `is_global` — مش «مش خاص». جرّبت
   اللائحتين و`is_private` بتفوّت: `100.64.0.0/10` (CGNAT) ما بترجع لا خاصّة
   ولا عامّة، فلائحة منع مبنية عليها كانت بتمرّقها. وبـIPv4 السماح بيقفل كل
   مدى بنسيته — benchmarking، documentation، 240/4 — بلا ما أعدّهن.
   بس **هاد ما مشي بـIPv6**: كان مكتوب هون إنّ السماح «بيقفل كل مدى بنسيته»،
   ومراجعة أمنية قاست إنّ `is_global` بترجّع True لـ`::/96` و
   `::ffff:0:0:0/96` و`5f00::/16` — يعني `::7f00:1` كان بيمرق. التصحيح شرط
   زايد: جوّا `2000::/3` (شوف `_V6_GLOBAL_UNICAST`). والاستثناءات اللي لازم
   تنضاف بالإيد لأنّ `is_global` بترجّع **True** إلهن: multicast، و
   `64:ff9b::/96` (NAT64 بيغلّف IPv4 جوّا IPv6، فـ`64:ff9b::7f00:1` هو
   `127.0.0.1` على شبكة فيها NAT64).

٢. **كل عنوان بينحلّ لازم يمرق، مش واحد منهن.** مضيف بيعلن A عام وA خاص
   هو تهرّب معروف، وصفحة بزنس حقيقية ما إلها سبب تعلن `127.0.0.1`.

٣. **التثبيت على العنوان المفحوص.** منفحص ثم منوصل **لنفس الـIP**، والمضيف
   الأصلي بيروح بهيدر `Host` وبـSNI. بلا هاد يضلّ في نافذة DNS rebinding:
   الفحص بيشوف عاماً والوصل بيحلّ من جديد فيطلع خاصّاً. (مفحوص إنه يمشي
   بـhttpx 0.28 والتحقّق من الشهادة بيضلّ شغّال.)

٤. **ولا تحويل تلقائي.** كل قفزة بتعيد ١ و٢ و٣، وبسقف. التحويل هو اللي
   بيخلّي أي فحص من جهة المنادي تجميلاً: رابط عام بريء بيعمل 302 لعنوان
   داخلي.

وفوقهن: التحقّق من الشهادة **شغّال** (كان مطفي)، وسقف لحجم الرد، ونصّ
الخطأ ما بيرجع للمنادي — بينلوغ وبيرجع كود. والأكواد هون مفصّلة عن قصد لأنّ
كودنا بيلزمه يفرّق؛ واللي بيطلع للمنادي بينهار لقيمة وحدة عند الحدّ —
`CALLER_ERROR` بـ`multi_scraper`، لأنّ الفرز بحدّ ذاته أوراكل.

**اللي هاد الملف ما بيعمله:** عزل شبكي. لو الكونتينر ما إله وصول للشبكة
الداخلية أصلاً، كل اللي فوق بيصير حزاماً ثانياً. هاد الجواب المعماري الصح
وهو مؤجّل عن قصد، مش منسي.

وهو الجواب **الكامل** كمان، لأنّ قاعدة العناوين ما بتنقفل من حيث المبدأ:
RFC 6052 بيخلّي المشغّل يختار أي بادئة لـNAT64، فما في لائحة بوادئ تغلّف IPv4
بينفع تكون كاملة. اللي تحت بيقفل المعروف منها؛ العزل هو اللي بيقفل الباقي.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse, urlunparse

import httpx

log = logging.getLogger(__name__)

MAX_REDIRECTS = 3
"""سقف القفزات. ثلاثة بتكفي لـwww→apex و http→https ومرّة احتياط."""

MAX_BYTES = 2 * 1024 * 1024
"""سقف حجم الرد، على البايتات اللي **وصلت** — مش على اللي طلع من فشّ.

صفحة بزنس بتوطّى بكتير. والسقف صادق لأنّا ما منفشّ شي أبداً (شوف
`safe_get`): اللي عدّيناه هو اللي نزل على السلك.

**وعند السقف منقصّ، ما منزتّ.** قبل هيك كان الرد كلّه بينرمى بـ`too_large`،
وهاد كان الانحدار السلوكي الوحيد بهالفرع: `www.cloudflare.com` مقيس
1.36 ميغا بلا ضغط — ٦٨٪ من السقف — فصفحة تسويق فيها SVG مدموج بتعدّيه وبترجع
صفر، وعلى `main` (اللي كانت تقبل الضغط) كانت بتزبط. والمستهلك بيرمي النصّ
لنموذج، والميغتين الأوّلتان نصّ تمام. فالوقفة ضلّت وقفة صارمة عند السقف —
الذاكرة محدودة متل قبل — بس اللي وصل بيرجع، معلّم `truncated`.
"""

DEFAULT_TIMEOUT = 15.0
"""ميزانية الجلب **كلّه**، مش لكل عملية.

مقيس على النسخة اللي قبل: `timeout` كان بينروح لـ`httpx.AsyncClient` وهي
بتطبّقه **لكل عملية**. سيرفر بينقّط بايت كل 0.6 ثانية حجز `safe_get(timeout=2.0)`
لـ**59.8 ثانية** وبعدها رجّع 200 — كل قراءة لحالها تحت السقف، والمجموع بلا سقف.
وعلى 15.0 الحقيقية، بايت كل 14 ثانية بيحجز سوكت ومعالج طلب وبَفَر بلا نهاية،
وسقف الميغتين ما بينفع لأنّ المهاجم بيضلّ تحته. واضربه بأربع قفزات، وبعشر
روابط متوازية، وبمدخل روابطه نصّ كتبه غريب.

فصار السقف واحد على كل شي: الحلّ، وكل قفزة، والقراءة. اللي المنادي بيطلبه هو
اللي بياخده.
"""

_DNS_WORKERS = 14
"""خيوط الحلّ: فوق فان-آوت الطلب الواحد وتحت العشرين الافتراضية.

`internal.py` بيسقّف بعشر روابط بالطلب الواحد وكلهن بينجلبوا بالتوازي، فبركة
بأربعة كانت بتسلسل حلّ طلب **شرعي** أربعة أربعة — عقدة إنتاجية على المسار
السليم، مش بس تحت الهجوم. وأربعتاش بتغطّي العشرة وبتضلّ معزولة تماماً عن
بركة الـAI (شوف `dns_executor`).
"""

_dns_executor: ThreadPoolExecutor | None = None
_dns_executor_lock = threading.Lock()


def dns_executor() -> ThreadPoolExecutor:
    """بركة خيوط **ملك هالملف** للحلّ، محدودة وبتنبني مرّة.

    كانت `asyncio.to_thread`، يعني الـ`ThreadPoolExecutor` الافتراضي للّوب —
    وهو مشترك. مقيس: ٦٠ طلب حلّ بيتعلّقوا عبّوا العشرين خيط وجوّعوا
    `asyncio.to_thread` ما إلها علاقة **أكتر من ٣ ثواني**. وعلى نفس البركة
    الافتراضية شغّالين `ai_client` و`llm_client` و`media` و`video_montage`.

    وهاد كان **انحداراً جابه هالفرع**: قبله httpx كانت بتحلّ عبر محدّد خيوط
    anyio الخاص، فما كان في وصل بين الاتنين. البركة المحدودة هون بترجّع الوصل
    لصفر: سكرابر بيتعلّق بيجوّع سكرابر، وبس. وهاد هو المكسب كلّه — عدم تناظر
    مقصود: تعلّق حلّ السكرابر بيوطّي السكرابر، وتعلّق مسار الـAI بيوطّي كل شي.

    **وخانة محجوزة ممكن تعيش أطول من ميزانية الوقت.** `socket.getaddrinfo`
    بخيط ما بتنلغى، فلمّا ميزانية `safe_get` تخلص الطلب بيرجع والخيط بيضلّ
    ماشي لحتّى محلّل النظام نفسه يستسلم — بتوقيته هو، مش بتوقيتنا. محلّل
    غير متزامن (aiodns) بيحلّ هاد بس بيجيب تبعية جديدة، فهو مؤجّل عن قصد؛
    والجواب الكامل أصلاً هو العزل الشبكي المذكور بأول الملف. والمعزول هون:
    الخانات اللي بتتعلّق خانات السكرابر.
    """
    global _dns_executor
    if _dns_executor is None:
        with _dns_executor_lock:
            if _dns_executor is None:
                _dns_executor = ThreadPoolExecutor(
                    max_workers=_DNS_WORKERS, thread_name_prefix="safe-fetch-dns"
                )
    return _dns_executor

_NAT64 = ipaddress.ip_network("64:ff9b::/96")

_V6_GLOBAL_UNICAST = ipaddress.ip_network("2000::/3")
"""المدى الوحيد اللي IANA بتوزّع منه يونيكاست عام بـIPv6.

**وهاد تصحيح لادّعاء طلع غلط، مش توكيد إله.** الملف كان بيحجّ إنّ السماح على
`is_global` «بيقفل كل مدى نسيته». مقيس على CPython 3.13: ما بيقفله.
`is_global` بترجّع **True** وما في غلاف IPv4 بينشال لتلاتة على الأقل:

- `::/96` (RFC 4291، IPv4-compatible): `::7f00:1` هو `127.0.0.1` ملبّس، ومرق.
  ونفسه لـ`::169.254.169.254` و`::10.0.0.1`.
- `::ffff:0:0:0/96` (RFC 2765، IPv4-translated): `::ffff:0:7f00:1` مرق كمان.
- `5f00::/16` (RFC 9602، SRv6): ما إله ذكر بجدول `_private_networks`.

والمهاجم ما بيحتاج أكتر من سجل `AAAA` — ولا حيلة DNS ولا توقيت.

وجدول الـstdlib نفسه مش أرضية: `nixpacks.toml` بيثبّت `PYTHON_VERSION = "3.12"`
والتست بتمشي على 3.13، وCVE-2024-4032 عاد كتب هالجداول بـ3.12.4/3.11.9 —
فـ«6to4 أصلاً مش عام» صحيحة على 3.13 وما كانت صحيحة قبلها. شرط `2000::/3` هو
اللي بيخلّي القاعدة ما تتعلّق بنسخة بايثون، وبيقفل كمان أي إشي IANA توزّعه قبل
ما الجدول يلحق.

وهو **لازم مش كافي**: `2002::/16` (6to4) جوّاه، وRFC 6052 بيخلّي المشغّل يختار
أي بادئة لـNAT64 — فيها بوادئ جوّا `2000::/3`. فكل فكّ غلاف تحت بيضلّ شغّال فوقه.
"""

_SAFE_SCHEMES = frozenset({"http", "https"})

_DEFAULT_PORTS = {"http": 80, "https": 443}


class UnsafeUrl(Exception):
    """الرابط بيشاور على محلّ ما منروحه، أو الجلب فشل.

    `code` كود مغلق للّوغ وللمنادي؛ `detail` للّوغ **وبس**. نصّ الاستثناء
    الأصلي ما بيرجع للمنادي: الرد اللي بيحمل `str(e)` بيصير أوراكل بيقول
    للمهاجم شو في جوّا الشبكة.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Fetched:
    """رد مقروء وجاهز. بيحمل اللي محلّات النداء بتستعمله وبس."""

    status_code: int
    text: str
    url: str
    truncated: bool = False
    """وصل للسقف وفي بعده. مين بيستعمله لازم يلوّغه — الصفحة ناقصة."""

    def json(self) -> object:
        return json.loads(self.text)


def _embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """الـIPv4 المغلّف جوّا IPv6، لو في.

    تلات أشكال بتغلّف IPv4: mapped (`::ffff:a.b.c.d`)، 6to4 (`2002::/16`)،
    و NAT64 (`64:ff9b::/96`). الأولان `is_global` بترجّع False إلهن فما
    بينحتاجوا هون، بس بنرجّعهن كمان عشان الفحص يكون على العنوان الحقيقي مش
    على غلافه.
    """
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def is_reachable(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """هل منسمح نوصل لهالعنوان؟ **سماح**: الأصل لأ.

    والغلاف بينشال قبل الحكم: `64:ff9b::7f00:1` لازم ينحكم عليه كـ
    `127.0.0.1` مش كعنوان IPv6 عامّ.

    وبـIPv6 السماح شرطان: جوّا `2000::/3` **و** `is_global` — لأنّ الشرط
    التاني وحده بيفوّت `::/96` و`::ffff:0:0:0/96` و`5f00::/16` (شوف
    `_V6_GLOBAL_UNICAST`).
    """
    if isinstance(ip, ipaddress.IPv6Address):
        inner = _embedded_v4(ip)
        if inner is not None:
            return is_reachable(inner)
        if ip not in _V6_GLOBAL_UNICAST:
            return False
    return bool(ip.is_global) and not ip.is_multicast


def vet_url(raw: str) -> tuple[str, str, int]:
    """`(scheme, host, port)` للرابط، أو `UnsafeUrl`.

    بيرفض كل إشي غير http/https، وبيرفض بيانات الدخول بالرابط
    (`https://user:pass@host/`): ما إلها محلّ بصفحة بزنس عامّة، ووجودها
    بيخلّي الرابط يقرا متل مضيف وهو مضيف تاني.
    """
    try:
        parsed = urlparse(raw)
    except ValueError as err:
        raise UnsafeUrl("bad_url", str(err)) from err

    scheme = (parsed.scheme or "").lower()
    if scheme not in _SAFE_SCHEMES:
        raise UnsafeUrl("bad_scheme", scheme)
    if parsed.username or parsed.password:
        raise UnsafeUrl("credentials_in_url")

    host = parsed.hostname
    if not host:
        raise UnsafeUrl("no_host")

    try:
        port = parsed.port or _DEFAULT_PORTS[scheme]
    except ValueError as err:
        raise UnsafeUrl("bad_port", str(err)) from err

    return scheme, host, port


async def resolve_vetted(host: str, port: int) -> str:
    """بيحلّ المضيف وبيفحص **كل** عنوان راجع، وبيرجّع واحد منهن.

    عنوان واحد ساقط بيسقّط الرابط كلّه (ضمانة ٢). ولو المضيف أصلاً عنوان
    رقمي، `getaddrinfo` بترجّعه كما هو فنفس الحكم بينطبق.
    """
    loop = asyncio.get_running_loop()
    try:
        # على بركة هالملف، مش الافتراضية: حلّ بيتعلّق ما بيجوّع مسار الـAI.
        infos = await loop.run_in_executor(
            dns_executor(), socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM
        )
    except OSError as err:
        raise UnsafeUrl("dns_failed", f"{host}: {err}") from err

    addresses = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(info[4][0]))
        except ValueError:
            continue
    if not addresses:
        raise UnsafeUrl("dns_empty", host)

    blocked = [str(ip) for ip in addresses if not is_reachable(ip)]
    if blocked:
        # المضيف باللوغ، مش بالرد: الرد بيحمل الكود وبس.
        log.warning(
            "[safe_fetch] refused %s — resolves to a non-public address: %s",
            host,
            ", ".join(blocked),
        )
        raise UnsafeUrl("host_not_public", f"{host} -> {blocked}")

    return str(addresses[0])


def _pin(url: str, ip: str, port: int, scheme: str) -> str:
    """نفس الرابط بالعنوان الرقمي مكان المضيف — والمسار والـquery كما هن."""
    literal = f"[{ip}]" if ipaddress.ip_address(ip).version == 6 else ip
    netloc = literal if port == _DEFAULT_PORTS[scheme] else f"{literal}:{port}"
    parsed = urlparse(url)
    return urlunparse(parsed._replace(netloc=netloc))


def _host_for_log(url: str) -> str:
    """المضيف وبس من رابط — للّوغ ولـ`detail`.

    كل سطور اللوغ بهالملف بتحمل المضيف مش الرابط، وهاد مقصود: الرابط بييجي
    من برّا وممكن يحمل توكن أو إيميل بالـquery، ومحلّ هالاشي ولا لوغ. ولو
    الرابط ما بينفك، منرجّع `?` — سطر لوغ ما بيصحّ يرمي.
    """
    try:
        return urlparse(url).hostname or "?"
    except ValueError:
        return "?"


def _host_header(host: str, port: int, scheme: str) -> str:
    literal = f"[{host}]" if ":" in host else host
    return literal if port == _DEFAULT_PORTS[scheme] else f"{literal}:{port}"


async def safe_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_BYTES,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Fetched:
    """جلب رابط من برّا، بالضمانات الأربعة فوق. بيرمي `UnsafeUrl`.

    `timeout` ميزانية **المجموع** (شوف `DEFAULT_TIMEOUT`): الحلّ والقفزات
    والقراءة كلهن جوّا سقف واحد، وانتهاؤه `UnsafeUrl("timeout")` — مش
    `TimeoutError` بتطلع للمنادي، لأنّ كل محلّات النداء بتلقط `UnsafeUrl`.

    `transport` للفحوص وبس — بالإنتاج بينضلّ `None` فـhttpx بتبني الافتراضي.
    """
    try:
        async with asyncio.timeout(timeout):
            return await _fetch(
                url,
                headers=headers,
                timeout=timeout,
                max_bytes=max_bytes,
                transport=transport,
            )
    except TimeoutError as err:
        host = _host_for_log(url)
        log.warning("[safe_fetch] %s ran out of its %.1fs budget", host, timeout)
        raise UnsafeUrl("timeout", f"{host} > {timeout}s") from err


async def _fetch(
    url: str,
    *,
    headers: dict[str, str] | None,
    timeout: float,
    max_bytes: int,
    transport: httpx.AsyncBaseTransport | None,
) -> Fetched:
    """جسم `safe_get`، جوّا ميزانية المجموع اللي بتلفّه."""
    current = url
    # `verify` مكتوب صريح مع إنه الافتراضي: كان `False` بهالمسار، فتركه
    # ضمنياً بيخلّي القارئ الجاي ما يعرف إنّ هاد قرار.
    #
    # و`timeout` هون سقف **لكل عملية** — وهو مش الضمانة، الضمانة هي ميزانية
    # المجموع اللي لافّة الدالة كلها. بيضلّ مفيد لأنه بيقطع عملية واحدة
    # معلّقة بوقتها بدل ما تاكل الميزانية كلها وما يوصل دور القفزة الجاي.
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        verify=True,
        transport=transport,
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            scheme, host, port = vet_url(current)
            ip = await resolve_vetted(host, port)
            # `httpx.Headers` مش dict: مفاتيحها ما بتفرّق بين كبير وصغير.
            # كان دمج dict عادي، فالفرض كان بيمشي بس على المفتاح `"Host"`
            # بحرفه الكبير. مقيس على السلك: منادي بيبعت `{"host": ...}` كان
            # بيطلع بهيدرين `Host`، ومنادي بيبعت `{"accept-encoding": "gzip"}`
            # كان بيطلع طالب gzip فعلاً — يعني فرضية «ما طلبنا ضغط» تنهار
            # والرد بينرفض `bad_encoding`. مش موصول اليوم (هيدراتنا بحرف كبير
            # وما بتحمل ولا واحد منهن) — فهاد قفل قبل ما ينفتح.
            request_headers = httpx.Headers(headers or {})
            request_headers["Host"] = _host_header(host, port, scheme)
            # **بلا ضغط، وبنفرضها فوق اللي المنادي بعته.** صفحة بتنقرا
            # لنصّها، فالضغط ما بيشتري إشي هون وبيجيب سطح هجوم كامل:
            # قنبلة فشّ، وتعدّد طبقات، وسقف بيعدّ شي والسلك بيحمل شي تاني.
            # وبلاه السقف بيصير صادقاً: اللي عدّيناه هو اللي نزل.
            request_headers["Accept-Encoding"] = "identity"
            try:
                async with client.stream(
                    "GET",
                    _pin(current, ip, port, scheme),
                    headers=request_headers,
                    # المضيف الأصلي للـSNI، وإلا التحقّق من الشهادة بيفشل
                    # لأنّا بنوصل لعنوان رقمي.
                    extensions={"sni_hostname": host},
                ) as response:
                    if response.is_redirect:
                        # هيدر `Location` مكرّر: httpx بتوصل القيم بـ`", "`،
                        # فـ`urljoin` كان بيشتغل على النصّ الموصول. مقيس:
                        # طلبنا `/ok,%20http://127.0.0.1:1/x`. مش تهرّب —
                        # المضيف بيجي من المكوّن الأول وبينفحص من جديد — بس
                        # رد متل هاد مش رد سيرفر سليم، فرفضه أصدق من ترقيعه.
                        locations = response.headers.get_list("location")
                        if len(locations) > 1:
                            raise UnsafeUrl("duplicate_location", host)
                        location = locations[0] if locations else ""
                        if not location:
                            raise UnsafeUrl("redirect_without_location", host)
                        # نسبةً للرابط الحالي: `Location` بيجوز يكون مساراً.
                        current = urljoin(current, location)
                        continue

                    # **ولا فشّ لبايتات ما إحنا اخترناها.** طلبنا `identity`،
                    # فرد بيرجع مضغوط هو سيرفر بيهمل الطلب — وتشغيل فاشّ
                    # عليه بيفتح قنبلة فشّ ما السقف بيمسكها: `aiter_bytes`
                    # بتفشّ **قبل** ما أعدّ، فقطعة خام وحدة (٦٤ كيلو) بتطلع
                    # عشرات الميغات بالذاكرة وبعدها بينتنتبه السقف. وخمس
                    # روابط بالتوازي بتضرب هاد بخمسة.
                    #
                    # فالرفض أرخص وأصدق من أي حساب نِسَب. ولو طلع موقع
                    # حقيقي بيهمل `identity`، بينبيّن كـ`bad_encoding`
                    # باللوغ ووقتها منضيف فشّ طبقة وحدة بـ`max_length`.
                    encoding = (
                        response.headers.get("content-encoding") or ""
                    ).strip().lower()
                    if encoding and encoding != "identity":
                        raise UnsafeUrl("bad_encoding", f"{host}: {encoding}")

                    body = bytearray()
                    truncated = False
                    # والرفض فوق هو اللي بيخلّي هالعدّ صادقاً: httpx بتختار
                    # الفاشّ من هيدر `Content-Encoding`، فبلا ترميز ما في
                    # فاشّ ممكن يشتغل — واللي بتطلعه `aiter_bytes` هون هو
                    # البايتات اللي وصلت. فالذاكرة محدودة بالسقف + قطعة خام.
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            # قصّ ووقوف، مش رفض — شوف `MAX_BYTES`. والقراءة
                            # بتوقف هون فالذاكرة ما بتزيد عن السقف + قطعة.
                            del body[max_bytes:]
                            truncated = True
                            log.warning(
                                "[safe_fetch] %s truncated at %d bytes", host, max_bytes
                            )
                            break
                    # `bytearray.decode` مباشرة: `bytes(body)` كان نسخة كاملة
                    # زايدة — ميغتين لكل جلب متوازي عند السقف.
                    text = body.decode(
                        response.charset_encoding or "utf-8", errors="replace"
                    )
                    return Fetched(response.status_code, text, current, truncated)
            except UnsafeUrl:
                raise
            except httpx.HTTPError as err:
                log.warning("[safe_fetch] %s failed: %s", host, err)
                raise UnsafeUrl("fetch_failed", f"{host}: {err}") from err

    # المضيف وبس، متل كل سطر تاني: `detail` بينلوغ، والرابط ممكن يحمل توكن.
    raise UnsafeUrl("too_many_redirects", _host_for_log(url))

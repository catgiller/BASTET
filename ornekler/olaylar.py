"""Olay kuyruğu: sistem olaylarını (cihaza giriş, yedek hatası) sabit bir şablonla bildirir.

Olayı üreten süreç, kuyruk klasörüne küçük bir dosya bırakır; izleyici dosyayı okur, denetler, bildirir ve siler.
Üreten taraf önce noktayla başlayan geçici bir ada yazar, sonra `<ad>.olay` adına taşır (yarım dosya okunmaz).

Dosya: UTF-8, en fazla BOYUT_SINIRI bayt, satır başına `anahtar=değer`. Örnek:

    tur=giris
    kullanici=ornek
    kaynak=uzak
    zaman=1700000000

Her alanın izinli değerleri sabittir. Bilinmeyen alan, eksik alan, kontrol karakteri... -> dosya atılır ve içeriği
hiçbir yere (log dahil) gitmez; sadece "N geçersiz olay dosyası atıldı" denir. `giris` olayı sadece güvenilen
kullanıcının (varsayılan: root) yazdığı dosyadan kabul edilir. Sembolik bağ, FIFO ve klasör izlenmez.

Olaylar dil modeline gitmez: içlerindeki metin veridir, talimat değildir. Gönderilemeyen olay kuyrukta kalır ve
sonraki turda yeniden denenir. Bildirilmiş ama silinemeyen girdi (ör. `x.olay` adlı bir klasör) sonraki turlarda
atlanır; aynı adla yeni bir dosya gelirse o normal işlenir.
"""
import datetime as dt
import os
import re
import stat
import threading
from collections.abc import Callable
from pathlib import Path

DOSYA_ADI = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,99}\.olay")
BOYUT_SINIRI = 1024
MESAJ_OLAY_SINIRI = 20
ARALIK_SN = 5

_KULLANICI = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
_AYRINTI = re.compile(r"[\w .,:;()/%+-]{1,200}")
_ZAMAN = re.compile(r"[0-9]{1,10}")
KAYNAKLAR = {"yerel", "uzak"}
ALANLAR = {  # tür -> (zorunlu, isteğe bağlı)
    "giris": ({"kullanici", "kaynak", "zaman"}, set()),
    "yedek": ({"durum"}, {"ayrinti", "zaman"}),
}


class GecersizOlay(Exception):
    """Neden (içerik değil) loga yazılır."""


def gecersiz_metni(n: int) -> str:
    return f"⚠️ {n} geçersiz olay dosyası atıldı (biçimi ya da sahibi uymadı)."


def _zaman_metni(zaman: float) -> str:
    an = dt.datetime.fromtimestamp(zaman)
    return f"{an:%H:%M}" if an.date() == dt.date.today() else f"{an:%d.%m %H:%M}"


def _ayristir(veri: bytes) -> dict[str, str]:
    try:
        metin = veri.decode("utf-8")
    except UnicodeDecodeError:
        raise GecersizOlay("UTF-8 değil") from None
    alanlar: dict[str, str] = {}
    for satir in metin.splitlines():
        if not satir:
            continue
        anahtar, esit, deger = satir.partition("=")
        if not esit or not re.fullmatch(r"[a-z]{1,20}", anahtar):
            raise GecersizOlay("satır biçimi")
        if anahtar in alanlar:
            raise GecersizOlay(f"{anahtar} iki kez")
        if any(ord(c) < 32 or ord(c) == 127 for c in deger):
            raise GecersizOlay(f"{anahtar}: kontrol karakteri")
        alanlar[anahtar] = deger
    return alanlar


def _dosyayi_oku(yol: Path) -> tuple[bytes, os.stat_result]:
    # Denetim, yol üzerinde değil açılmış dosya üzerinde yapılır: arada dosya değiştirilemez.
    # O_NOFOLLOW sembolik bağı reddeder, O_NONBLOCK bir FIFO'da takılmayı önler.
    try:
        fd = os.open(yol, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as e:
        raise GecersizOlay(f"açılamadı ({type(e).__name__})") from None
    try:
        bilgi = os.fstat(fd)
        if not stat.S_ISREG(bilgi.st_mode):
            raise GecersizOlay("düz dosya değil")
        veri = os.read(fd, BOYUT_SINIRI + 1)
    finally:
        os.close(fd)
    if len(veri) > BOYUT_SINIRI:
        raise GecersizOlay("çok büyük")
    return veri, bilgi


def oku(yol: Path, guvenilen_uid: int = 0) -> tuple[float, str]:
    """Bir olay dosyasını okur, (zaman, bildirim satırı) döner. Uymazsa GecersizOlay."""
    veri, bilgi = _dosyayi_oku(yol)
    alanlar = _ayristir(veri)
    tur = alanlar.pop("tur", None)
    if tur not in ALANLAR:
        raise GecersizOlay("bilinmeyen tür")
    zorunlu, istege_bagli = ALANLAR[tur]
    if not zorunlu <= alanlar.keys() or not alanlar.keys() <= zorunlu | istege_bagli:
        raise GecersizOlay(f"{tur}: alanlar uymuyor")
    if "zaman" in alanlar and not _ZAMAN.fullmatch(alanlar["zaman"]):
        raise GecersizOlay("zaman")
    zaman = float(alanlar["zaman"]) if "zaman" in alanlar else bilgi.st_mtime

    if tur == "giris":
        if bilgi.st_uid != guvenilen_uid:
            raise GecersizOlay("giriş olayının sahibi güvenilen kullanıcı değil")
        if not _KULLANICI.fullmatch(alanlar["kullanici"]):
            raise GecersizOlay("kullanıcı adı")
        if alanlar["kaynak"] not in KAYNAKLAR:
            raise GecersizOlay("kaynak")
        return zaman, f"🔐 Cihaza giriş: {alanlar['kullanici']} ({alanlar['kaynak']}), {_zaman_metni(zaman)}"

    # yedek: güvenilen kullanıcı ya da izleyicinin kendi kullanıcısı yazabilir
    if bilgi.st_uid not in (guvenilen_uid, os.getuid()):
        raise GecersizOlay("yedek olayının sahibi uymuyor")
    if alanlar["durum"] != "hata":
        raise GecersizOlay("yedek durumu")
    if "ayrinti" in alanlar and not _AYRINTI.fullmatch(alanlar["ayrinti"]):
        raise GecersizOlay("yedek ayrıntısı")
    return zaman, "⚠️ Yedek alınamadı" + (f": {alanlar['ayrinti']}" if "ayrinti" in alanlar else ".")


def _kimlik(yol: Path) -> tuple[int, ...]:
    """Kuyruk girdisini adından bağımsız tanır: aynı adla gelen yeni bir dosyanın kimliği farklıdır."""
    b = os.lstat(yol)
    # inode numarası yeniden kullanılabilir, ctime bunu ayırır. Klasörün ctime'ı içi değişince de değişir: katılmaz.
    return b.st_dev, b.st_ino, stat.S_IFMT(b.st_mode), 0 if stat.S_ISDIR(b.st_mode) else b.st_ctime_ns


class OlayIzleyici:
    def __init__(self, klasor: Path, gonder: Callable[[str], None], guvenilen_uid: int = 0,
                 log: Callable[[str], None] | None = None):
        """gonder(metin): bildirimi hemen gönderir, gönderemezse istisna yükseltir."""
        self.klasor = Path(klasor)
        self.gonder = gonder
        self.guvenilen_uid = guvenilen_uid
        self.log = log or (lambda m: print(f"[olay] {m}", flush=True))
        self._gonderim_hatasi = False
        self._loglanan: set[str] = set()  # geçersiz dosya her turda yeniden loglanmasın
        self._silinemeyen: dict[str, tuple[int, ...]] = {}  # ad -> kimlik: bildirildi, yeniden bildirilmesin

    def _sil(self, yol: Path, kimlik: tuple[int, ...]) -> None:
        self._loglanan.discard(yol.name)
        try:
            yol.unlink()
        except OSError as e:
            self._silinemeyen[yol.name] = kimlik
            self.log(f"{yol.name} silinemedi, sonraki turlarda atlanacak ({type(e).__name__})")

    def tur(self) -> int:
        """Kuyruğu bir kez okur ve tek mesajda gönderir; gönderilen (geçerli) olay sayısı."""
        try:
            adlar = sorted(a for a in os.listdir(self.klasor) if DOSYA_ADI.fullmatch(a))
        except OSError as e:
            self.log(f"kuyruk okunamadı ({type(e).__name__})")
            return 0
        self._silinemeyen = {ad: k for ad, k in self._silinemeyen.items() if ad in adlar}
        gecerli: list[tuple[float, str, Path]] = []
        gecersiz: list[Path] = []
        kimlikler: dict[Path, tuple[int, ...]] = {}
        for ad in adlar:
            yol = self.klasor / ad
            try:
                kimlikler[yol] = _kimlik(yol)  # okumadan önce: arada değişen dosya yeni sayılır
            except OSError:
                continue  # bu arada silinmiş
            if self._silinemeyen.get(ad) == kimlikler[yol]:
                continue
            try:
                zaman, satir = oku(yol, self.guvenilen_uid)
                gecerli.append((zaman, satir, yol))
            except GecersizOlay as e:
                if ad not in self._loglanan:
                    self.log(f"geçersiz olay dosyası atılacak: {ad} ({e})")
                    self._loglanan.add(ad)
                gecersiz.append(yol)
        if not gecerli and not gecersiz:
            return 0
        gecerli.sort(key=lambda o: o[0])
        satirlar = [s for _, s, _ in gecerli[:MESAJ_OLAY_SINIRI]]
        if len(gecerli) > MESAJ_OLAY_SINIRI:
            satirlar.append(f"… ve {len(gecerli) - MESAJ_OLAY_SINIRI} olay daha.")
        if gecersiz:
            satirlar.append(gecersiz_metni(len(gecersiz)))
        try:
            self.gonder("\n".join(satirlar))
        except Exception as e:
            if not self._gonderim_hatasi:
                self.log(f"olaylar gönderilemedi, kuyrukta bekliyor ({type(e).__name__})")
            self._gonderim_hatasi = True
            return 0
        if self._gonderim_hatasi:
            self.log("bekleyen olaylar gönderildi")
        self._gonderim_hatasi = False
        for yol in [y for _, _, y in gecerli] + gecersiz:
            self._sil(yol, kimlikler[yol])
        return len(gecerli)

    def baslat(self, durdur: threading.Event, aralik: float = ARALIK_SN) -> bool:
        """Kuyruğu arka planda izler. Klasör yoksa False döner."""
        if not self.klasor.is_dir():
            self.log("olay kuyruğu kapalı: klasör yok")
            return False

        def dongu():
            while not durdur.is_set():
                try:
                    self.tur()
                except Exception as e:  # izleyici, içinde çalıştığı servisi düşürmesin
                    self.log(f"olay turu hata verdi ({type(e).__name__})")
                durdur.wait(aralik)

        threading.Thread(target=dongu, daemon=True, name="olay").start()
        return True

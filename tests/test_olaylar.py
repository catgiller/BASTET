"""Olay kuyruğu: geçici bir klasör ve sahte bir gonder() ile. Ağ ya da root yetkisi gerekmez.

"Güvenilen kullanıcının dosyası" kuralı, testi çalıştıran kullanıcının uid'iyle denenir.
"""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ornekler import olaylar

BEN = os.getuid()


class OlayKuyrugu(unittest.TestCase):
    def setUp(self):
        gecici = tempfile.TemporaryDirectory()
        self.addCleanup(gecici.cleanup)
        self.kok = Path(gecici.name)
        self.klasor = self.kok / "olay"
        self.klasor.mkdir()
        self.giden: list[str] = []
        self.hata: Exception | None = None
        self.loglar: list[str] = []

    def gonder(self, metin: str) -> None:
        if self.hata:
            raise self.hata
        self.giden.append(metin)

    def izleyici(self, guvenilen_uid: int = BEN) -> olaylar.OlayIzleyici:
        return olaylar.OlayIzleyici(self.klasor, self.gonder, guvenilen_uid, self.loglar.append)

    def yaz(self, ad: str, icerik: str | bytes) -> Path:
        yol = self.klasor / ad
        yol.write_bytes(icerik.encode() if isinstance(icerik, str) else icerik)
        return yol

    def giris(self, ad: str = "1.olay", kullanici: str = "ornek", kaynak: str = "uzak",
              zaman: float | None = None) -> Path:
        zaman = int(time.time() if zaman is None else zaman)
        return self.yaz(ad, f"tur=giris\nkullanici={kullanici}\nkaynak={kaynak}\nzaman={zaman}\n")

    def test_giris_bildirilir_dosya_silinir(self):
        yol = self.giris()
        self.assertEqual(self.izleyici().tur(), 1)
        self.assertEqual(len(self.giden), 1)
        self.assertRegex(self.giden[0], r"^🔐 Cihaza giriş: ornek \(uzak\), .*\d\d:\d\d$")
        self.assertFalse(yol.exists())

    def test_eski_gunun_tarihi_yazilir(self):
        self.giris(zaman=time.time() - 3 * 86400)
        self.izleyici().tur()
        self.assertRegex(self.giden[0], r", \d\d\.\d\d \d\d:\d\d$")

    def test_ayni_turdakiler_tek_mesaj_zaman_sirasiyla(self):
        simdi = time.time()
        self.giris("b.olay", kullanici="once", zaman=simdi - 60)
        self.giris("a.olay", kullanici="sonra", zaman=simdi - 30)
        self.yaz("c.olay", "tur=yedek\ndurum=hata\nayrinti=döküm başarısız (kod 1)\n")
        self.assertEqual(self.izleyici().tur(), 3)
        self.assertEqual(len(self.giden), 1)
        satirlar = self.giden[0].splitlines()
        self.assertIn("once", satirlar[0])
        self.assertIn("sonra", satirlar[1])
        self.assertEqual(satirlar[2], "⚠️ Yedek alınamadı: döküm başarısız (kod 1)")
        self.assertEqual(list(self.klasor.iterdir()), [])

    def test_gonderilemezse_dosyalar_kalir(self):
        yol = self.giris()
        self.hata = ConnectionError("ağ yok")
        iz = self.izleyici()
        self.assertEqual(iz.tur(), 0)
        self.assertEqual(iz.tur(), 0)
        self.assertTrue(yol.exists())
        self.assertEqual(len([s for s in self.loglar if "gönderilemedi" in s]), 1, "her turda log basmamalı")
        self.hata = None
        self.assertEqual(iz.tur(), 1)
        self.assertFalse(yol.exists())

    def test_gecersiz_dosyalar_atilir_icerigi_gitmez(self):
        kotu = {
            "kontrol.olay": "tur=giris\nkullanici=ornek\x1b[31m\nkaynak=uzak\nzaman=1\n",
            "fazla.olay": "tur=giris\nkullanici=ornek\nkaynak=uzak\nzaman=1\nkomut=KOTU\n",
            "eksik.olay": "tur=giris\nkullanici=ornek\n",
            "kaynak.olay": "tur=giris\nkullanici=ornek\nkaynak=KOTU\nzaman=1\n",
            "zaman.olay": "tur=giris\nkullanici=ornek\nkaynak=uzak\nzaman=999999999999\n",
            "tur.olay": "tur=model\nmetin=KOTU\n",
            "uzun.olay": "tur=yedek\ndurum=hata\nayrinti=" + "a" * 5000 + "\n",
            "utf.olay": b"tur=yedek\ndurum=hata\nayrinti=\xff\xfe\n",
            "cift.olay": "tur=giris\ntur=giris\nkullanici=ornek\nkaynak=uzak\nzaman=1\n",
            "ayrinti.olay": "tur=yedek\ndurum=hata\nayrinti=<b>KOTU</b>\n",
        }
        for ad, icerik in kotu.items():
            self.yaz(ad, icerik)
        self.assertEqual(self.izleyici().tur(), 0)
        self.assertEqual(self.giden, [olaylar.gecersiz_metni(len(kotu))])
        self.assertEqual(list(self.klasor.iterdir()), [])
        self.assertEqual(len(self.loglar), len(kotu), self.loglar)
        self.assertFalse([s for s in self.loglar if "KOTU" in s], "log içerik taşımamalı")

    def test_giris_olayi_sadece_guvenilen_kullanicidan(self):
        self.giris()
        self.yaz("yedek.olay", "tur=yedek\ndurum=hata\n")
        self.assertEqual(self.izleyici(guvenilen_uid=BEN + 1).tur(), 1)
        self.assertEqual(self.giden, ["⚠️ Yedek alınamadı.\n" + olaylar.gecersiz_metni(1)])
        self.assertTrue([s for s in self.loglar if "sahibi" in s], self.loglar)

    def test_sembolik_bag_izlenmez(self):
        hedef = self.kok / "baska.txt"
        hedef.write_text("tur=yedek\ndurum=hata\n")
        (self.klasor / "bag.olay").symlink_to(hedef)
        self.izleyici().tur()
        self.assertEqual(self.giden, [olaylar.gecersiz_metni(1)])
        self.assertTrue(hedef.exists(), "hedef silinmemeli")
        self.assertFalse((self.klasor / "bag.olay").is_symlink())

    def test_fifo_bekletmez(self):
        os.mkfifo(self.klasor / "boru.olay")
        is_parcasi = threading.Thread(target=self.izleyici().tur, daemon=True)
        is_parcasi.start()
        is_parcasi.join(5)
        self.assertFalse(is_parcasi.is_alive(), "FIFO açılırken takıldı")
        self.assertEqual(self.giden, [olaylar.gecersiz_metni(1)])

    def test_silinemeyen_klasor_bir_kez_bildirilir(self):
        klasor = self.klasor / "x.olay"
        klasor.mkdir()
        iz = self.izleyici()
        iz.tur()
        (klasor / "ici.txt").write_text("içi değişse de aynı klasör")
        iz.tur()
        iz.tur()
        self.assertEqual(self.giden, [olaylar.gecersiz_metni(1)])
        self.assertEqual(len([s for s in self.loglar if "silinemedi" in s]), 1, self.loglar)
        # Klasör dururken gelen başka olaylar normal işlenir
        self.giris("y.olay")
        self.assertEqual(iz.tur(), 1)
        self.assertNotIn("geçersiz", self.giden[1])
        # Klasör gidip aynı adla dosya gelince o da işlenir
        (klasor / "ici.txt").unlink()
        klasor.rmdir()
        yol = self.giris("x.olay")
        self.assertEqual(iz.tur(), 1)
        self.assertEqual(len(self.giden), 3)
        self.assertFalse(yol.exists())

    def test_silinemeyen_gecerli_olay_bir_kez_bildirilir(self):
        yol = self.giris("x.olay", kullanici="ilk")
        iz = self.izleyici()
        with mock.patch.object(Path, "unlink", side_effect=PermissionError):
            self.assertEqual(iz.tur(), 1)
            self.assertEqual(iz.tur(), 0)
        self.assertEqual(iz.tur(), 0)
        self.assertEqual(len(self.giden), 1)
        self.assertTrue(yol.exists())
        # Aynı adla yeni bir dosya (geçici ad + taşıma) normal işlenir ve silinir
        self.giris(".yeni", kullanici="ikinci").replace(yol)
        self.assertEqual(iz.tur(), 1)
        self.assertEqual(len(self.giden), 2)
        self.assertIn("ikinci", self.giden[1])
        self.assertFalse(yol.exists())

    def test_yazilmakta_olan_dosyaya_dokunulmaz(self):
        gecici = self.yaz(".yeni.tmp", "tur=giris\n")
        self.yaz("not.txt", "tur=giris\n")
        self.assertEqual(self.izleyici().tur(), 0)
        self.assertEqual(self.giden, [])
        self.assertTrue(gecici.exists())

    def test_cok_olay_tek_mesajda_sinirli(self):
        toplam = olaylar.MESAJ_OLAY_SINIRI + 10
        for i in range(toplam):
            self.giris(f"{i:03d}.olay")
        self.assertEqual(self.izleyici().tur(), toplam)
        satirlar = self.giden[0].splitlines()
        self.assertEqual(len(satirlar), olaylar.MESAJ_OLAY_SINIRI + 1)
        self.assertEqual(satirlar[-1], "… ve 10 olay daha.")

    def test_arka_planda_izler(self):
        durdur, geldi = threading.Event(), threading.Event()
        self.addCleanup(durdur.set)
        iz = olaylar.OlayIzleyici(self.klasor, lambda _: geldi.set(), BEN, self.loglar.append)
        self.assertTrue(iz.baslat(durdur, aralik=0.02))
        self.yaz(".gecici", "tur=yedek\ndurum=hata\n").rename(self.klasor / "1.olay")
        self.assertTrue(geldi.wait(5))

    def test_klasor_yoksa_izleyici_kapali(self):
        iz = olaylar.OlayIzleyici(self.kok / "yok", self.gonder, log=self.loglar.append)
        self.assertFalse(iz.baslat(threading.Event()))
        self.assertTrue([s for s in self.loglar if "kapalı" in s], self.loglar)


if __name__ == "__main__":
    unittest.main()

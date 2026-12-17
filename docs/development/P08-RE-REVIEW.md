# P08 bağımsız ikinci inceleme

18 Aralık 2026 · **P08 tamamlandı.** [İlk incelemedeki](P08-CODEX-REVIEW.md)
iki bulgu [revizyondan](P08-REVISION.md) sonra doğrulandı ve kapatıldı.

**R1 — Bekleyen worker'ın kapanması.** [Oturum iş parçacığı](../../src/cycles_studio/debugger.py#L131)
boşta her 250 ms'de bir [süreç durumunu](../../src/cycles_studio/adapter.py#L336)
kontrol ediyor. Bu kontrol sanal cihaza komut göndermiyor. İzole OS 1.13
testinde duraklama sırasında worker sonlandırıldığında pencere kendiliğinden
hatayı gösterdi, okumaları temizledi ve geçici dizini kaldırdı. Yeniden
başlatma ve ikinci worker kapanırken End Session işlemi de geçti.
Süreç hayatta kalıp yanıt vermeyi keserse bunu sonraki komut ortaya çıkarır.

**R2 — Aynı zamanda değişen register değerleri.** [Pencere](../../src/cycles_studio/debugger.py#L470)
hem zamanı hem değerleri karşılaştırıyor. Önceki Qt deneyini tekrar ettim.
A7 ve D7 değiştiğinde etiketler ve yığın güncellendi. Read at A7 sonrasında
işaretler korundu. Kalıcı test PC ve SR'yi de kapsıyor. Sabitlenmiş motorda
sentetik komutlarla aynı zamanda duruş doğrulandı. Stok firmware üzerinde
CPU duruşu gözlenmedi.

**Kanıt ve kapsam.** Stok testiyle eşzamanlı çalışan hedefli Qt ve adaptör
paketinde 108 testten 76'sı geçti, 32'si atlandı. Ayrı OS 1.13 testi
`DebuggerStock.test_worker_death_at_rest` 88,5 saniyede geçti. Testler kendi
süreçlerinin oluşturduğu dizinleri izledi. P01 motorunda 21 test geçti,
kendi başlatıcısı atlandı. Bu testler üst paketle örtüşüyor. Yedi Python
dosyasında Ruff kontrolleri geçti. Tam proje paketi tekrarlanmadı. Git
indeksi boş olduğundan indeks denetimi hiçbir dosyayı doğrulamadı.

Kılavuzdaki iki eski sınırlama düzeltildi. Tek komut ilerletme ve breakpoint
desteği kapsam dışında kalıyor.

# P07 bağımsız ikinci inceleme

17 Aralık 2026 · **Değişiklik gerekli.** [İlk incelemedeki](P07-REVİEW.md)
üç bulgu kapandı. [Revizyon](P07-REVISION.md) ile gelen v3 arşivlerinde bir
kayıt doğrulama sorunu açık kaldı.

## R4 · Orta — Oturum sırasında arşiv kaybolursa kayıt başarılı bildiriliyor

[Depo açılırken](../../src/cycles_studio/storage.py#L342) tüm arşivlerin
SHA-256 değerleri doğrulanıyor. [Kayıt sırasında](../../src/cycles_studio/storage.py#L590)
`_unchanged()` yalnızca `index.json` içeriğini tekrar okuyor. Oturum boyunca
bir arşiv kaybolur veya bozulursa [publish](../../src/cycles_studio/storage.py#L638)
başarılı dönebiliyor. [Adaptör](../../src/cycles_studio/adapter.py#L578) bu
sonucu kaydedildi olarak işaretliyor. Sonraki açılış reddediliyor. Bu durum
[kılavuzdaki arşiv hasarı garantisiyle](P07.md#recovery-guarantees) çelişiyor.

Sadece v3 depolar ve kilit alındıktan sonra oluşan hasar etkileniyor.
Normal ikinci Studio yazarı kilitli. Deneylerde arızayı dışarıdan oluşturduk.
İmajların silindiğine dair bulgu yok.

### Tekrar üretim

1. Özel geçici dizinde `StorageCapacity.version_1(6500)` ile A oluştur.
   `save(b"B")` ile iki arşivli v3 depoya geç.
2. Yeni yazma kilidini al, B'yi `stage` ile hazırla. Kilidi bırakmadan
   en eski arşivde ilk `null` değerini `true` ile değiştir. Boyutu sabit
   tut ve dosya modunu 0400'e geri getir.
3. C'yi yayımla. Hata dönmedi, etkin özet değişti. Ayrı bir denemede aynı B
   tekrar yayımlandığında da hata dönmedi. Her iki durumda da kilidi bırakıp
   `store.status()` çağırınca dizin hasarı hatası alındı.
4. Beş arşivli ayrı bir depoda en yeni arşivi geçici olarak taşıyınca da
   C kabul edildi ve ardından depo açılamadı.

### Kabul ölçütü

Mevcut arşiv zincirini yeni dizini etkinleştirmeden önce ve içerik değişmemişse
başarı bildirmeden önce tekrar doğrulayın. Eksik veya özeti tutmayan arşivde
`StorageError` dönmeli, eski `index.json` baytları korunmalı ve adaptör kayıt
başarısı bildirmemeli. Yeni ve eski halkalar için kalıcı test ekleyin. Testte
hasarı geri aldıktan sonra B ve geçmiş aynı sırayla erişilebilir olmalı.
Mevcut [arşiv testi](../../tests/unit/test_storage.py#L738) hasarı kilit
alınmadan önce oluşturuyor.

## Kapanan bulgular ve ek kontroller

- **R1** — Sınırda sıfırlama, yeni kayıt ve ardışık geri alma testleri geçti.
  Ek deneyde 9.700 v1 kaydından başlayıp üç kez daha arşiv oluşturdum. Beş
  arşivde 12.463 kimlik sırasını korudu. İlk kayda dönüş ve geri alma çalıştı.
  İlk denemede hazırladığım veri tek dosya sınırını geçti ve beklendiği gibi
  reddedildi. Geçerli boyutlarla deney tekrarlandı.
- **R2** — Aynı içeriğin kaydında EIO ve ardından olası ENOSPC için hata
  enjeksiyonu yaptım. Okuma hatasında işlem durdu, B tekrar açıldı ve
  bütünlük kontrolü geçti.
- **R3** — 6.000, 6.500 ve 9.000 kayıtlı v1 dönüşüm testleri ve ek 9.700
  kayıtlı deney geçti. Kapasite kontrolü ilerideki boş alanı garanti etmiyor.

## Kapsam

Python 3.12.14, Qt offscreen, `tests.unit.test_storage` ile
`tests.integration` altındaki `test_storage_explorer`, `test_firmware_manager`
ve `test_storage` birlikte çalıştırıldı. 76 testin 73'ü geçti, 3'ü atlandı.
Bu incelemede stok firmware testleri yeniden çalıştırılmadı. Git verileri
erişilemediği için geçmiş ve indeks doğrulanamadı. Ek deneyler geçici
depolarda yapıldı. Üretim kodu ve testler değiştirilmedi.

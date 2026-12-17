# P07 bağımsız kod incelemesi

17 Aralık 2026 · **Karar — P07 açık kalmalı.** Üç bulgu da geçici, özel dizinlerde
`tests.unit.test_storage.StorageCase` kullanılarak yeniden üretildi.
[Uygulama raporu](P07-REVIEW.md) ve [kullanım kılavuzu](P07.md) ayrı tutuldu.

## 1 · Yüksek — Başarılı sıfırlama geri alınamayabiliyor

[storage.py L493–544](../../src/cycles_studio/storage.py#L493) içinde reset ve restore,
önceki durumu saklamak için aynı sınıra tabi yeni bir kayıt ekliyor.
4 KiB rezerv yalnızca oturum kaydına açık. Silme veya arşivleme yolu yok.

- Etkin A imajına işaret eden 5.273 geçerli, isimsiz ve aynı zaman damgalı
  manuel kaydı olan v2 dizininde anlık görüntüler için 285 bayt kaldı.
- `rollback = drive.reset()` başarılı oldu. B imajını yayımladıktan sonra
  `drive.restore(rollback)` dizin boyutu sınırına takıldı.
- A diskte duruyor. Kullanıcı desteklenen işlemlerle A'ya dönemiyor.
  Mevcut sınır testi yalnızca sonraki oturumun kaydedilebildiğini denetliyor.

**Düzeltme ve kabul** — Geri alma için ayrı kapasite ayırın veya geçmişi
kaybetmeden büyütebilen bir dizin kullanın. Geri dönüş garanti edilemiyorsa
değişikliği baştan reddedin. Sınırda reset → farklı kayıt → geri alma
ve restore → geri alma zincirlerini yeni bir lease ile sınayın. Hem A hem B
erişilebilir kalmalı.

## 2 · Yüksek — Geçici okuma hatası sağlam etkin imajı erişilemez kılabiliyor

[storage.py L330–337](../../src/cycles_studio/storage.py#L330) her OSError sonucunu
hasar sayıyor. [L477–487](../../src/cycles_studio/storage.py#L477) aynı özete sahip
dosyayı yeni kopya hazır olmadan dizinin bildiği addan taşıyor.

- A'yı kaydedip aynı içeriği yeniden yayımlarken yalnızca mevcut imajın
  açılışında EIO, ardından geçici dosyanın fchmod çağrısında ENOSPC üretildi.
- İşlem son kaydın değişmediğini bildirdi. Hata enjeksiyonu kaldırıldığında
  `check()` etkin imajı `missing` olarak raporladı. Bir `.damaged-*` dosyası
  kaldı. Bu iki hata birlikte gerekiyor ya da ilk hatadan sonra iki rename
  arasında süreç kesilmeli. Baytların silindiği gözlenmedi.
- Mevcut yazma hatası testi her seferinde yeni içerik kullanıyor, dolayısıyla
  aynı özetin yeniden kullanıldığı yolu kapsamıyor.

**Düzeltme ve kabul** — Okuma hatasını kanıtlanmış bozulmadan ayırın. EIO veya
erişim hatasında mevcut adı koruyup işlemi durdurun. Onarımda yeni kopyayı
önce hazırlayıp iki dosyayı da koruyan atomik geçiş kullanın. Hata sonrasında
yeni bir okuyucuyla hem `check()` hem A'nın `stage()` işlemi başarılı olmalı.

## 3 · Orta — Büyük v1 dizininde kayıt hatası ancak oturum sonunda ortaya çıkıyor

[storage.py L230–258](../../src/cycles_studio/storage.py#L230) eski kayıtları
genişletiyor. Yeni boyut [yazma aşamasında](../../src/cycles_studio/storage.py#L434)
denetleniyor. [adapter.py L578–584](../../src/cycles_studio/adapter.py#L578)
başarısız kayıttan sonra da oturum dizinini kaldırıyor.

- A'ya bağlı 6.500 farklı UUID içeren geçerli v1 dizini 702.107 bayttı.
  Sıkıştırılmış JSON biçimindeki v2 karşılığı 1.111.618 bayt ile 1 MiB'ı aştı.
- A başarıyla hazırlandı. B yayımlanırken boyut hatası alındı ve A etkin kaldı.
  Aynı deneyde 6.000 kayıtla dönüşüm sınırın altında kaldı.
- Böyle bir depoda kullanıcı kalıcı oturum açabiliyor ancak değişikliklerini
  kaydedemiyor. Bu sonuç depolama katmanında doğrulandı. Oturum temizliğinin
  etkisi kaynak kodundan değerlendirildi.

**Düzeltme ve kabul** — Geçerli v1 depolarını taşıyabilecek bir biçim sağlayın.
Geçiş mümkün olana kadar kalıcı açılıştan önce yeni etkin özet ve zaman
damgası dahil boyutu denetleyin. Salt okunur erişimi koruyun. Sınırın iki
yanındaki örneklerde eski kayıtların tamamının korunduğunu sınayın.

## Doğrulama ve kapsam

- Python 3.12.14 ve Qt offscreen ile `tests.unit.test_storage`,
  `tests.integration.test_storage_explorer` ve `tests.integration.test_storage`
  birlikte çalıştırıldı. 48 testten 46'sı geçti, iki stok testi ilk koşuda atlandı.
- Ardından izole OS 1.13 ile `StockStorageExplorer` tek başına geçti (88,6 s).
  Kalıcı açılış, temiz durdurma, anlık görüntü ve bütünlük kontrolü doğrulandı.
  Yedi açılışlı stok senaryosu tekrarlanmadı. Bu senaryonun önceki sonucu
  uygulama raporuna aittir. Fiziksel cihaz hakkında sonuç çıkarılamaz.
- Git HEAD ve indeks erişilemediğinden inceleme mevcut kaynaklara dayanıyor.
  Çalışma ağacı taraması 93 dosyayı kabul etti. Git indeks kontrolü açık.
- Üç ek deney tek seferlikti. Üretim kodu ve test dosyaları değiştirilmedi.

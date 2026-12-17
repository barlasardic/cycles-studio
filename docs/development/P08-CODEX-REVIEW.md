# P08 bağımsız kod incelemesi

17 Aralık 2026 · **Değişiklik gerekli.** İki hata, debugger'ın bir duruş
sonrasında gösterdiği durumu güvenilmez kılıyor. P08 açık kalmalı.
[Uygulama raporu](P08-REVIEW.md) ve [kullanım kılavuzu](P08.md).

## R1 · Yüksek — Duraklatılmış oturumda worker kaybı fark edilmiyor

[DebugSession.run](../../src/cycles_studio/debugger.py#L114) komut kuyruğunda
süresiz bekliyor. Beklerken alt sürecin durumunu kontrol etmiyor.
İstek zaman aşımı yalnızca yürümekte olan bir komutu koruyor.
[Mevcut çökme testi](../../tests/integration/test_debugger.py#L467) worker'ı
Run sırasında sonlandırıyor.

**Bağımsız deney.** Qt offscreen ve izole OS 1.13 ile açılış tamamlandıktan
sonra ilk duraklamada yalnızca testin başlattığı worker sürecini sonlandırdım.
Sürecin çıktığını doğrulayıp Qt olay döngüsünü 32 saniye çalıştırdım.
Pencere hâlâ Paused durumundaydı. Son okumalar görünüyordu ve oturum dizini
yerinde duruyordu. End Session ile WorkerDied raporlandı, değerler temizlendi
ve oturum dizini kaldırıldı. Burada sorun temizliğin yeni komuta bağlı olması.

**Kabul.** Komut yokken de süreç çıkışını oturuma sahip iş parçacığında
izleyin. Paused ve guest halted durumlarında worker ölürse kullanıcı işlem
yapmadan hata gösterilmeli, değerler temizlenmeli, dizin kaldırılmalı ve yeni
oturum açılabilmeli. Normal duraklama sırasında sanal zamanı ilerletmeyin.
End Session ile eşzamanlı kapanışta temizliğin tek kez çalıştığını sınayın.

## R2 · Orta — Zaman değişmeden duran CPU için eski register değerleri gösteriliyor

[Debugger._show_registers](../../src/cycles_studio/debugger.py#L461)
aynı zaman damgasını görünce döngüden çıkıyor. Son okuma ve yığın güncellenirken
register etiketleri önceki okumada kalıyor. SR açıklaması ile sayısal SR
gösterimi de birbirinden ayrılabilir.

**Bağımsız deneyler.** Sabitlenmiş digiemu motorunda sentetik bir komut dizisi
D7'yi değiştirdi ve PC sıfıra gelince durdu. Zaman sayacı ilerlemedi.
`emu/longrun.py` içindeki `spin`, bazı duruşlarda `pits.now` güncellemesinden
önce döngüden çıkıyor. Ayrı bir Qt offscreen testinde aynı zaman damgasında
A7 ve D7 değişerek duran bir oturum kullandım. İki etiket de eski kaldı.
Yığın yeni A7'yi gösterdi. Read at A7 sonrasında da tutarsızlık sürdü.
Stok firmware üzerinde gerçek bir CPU duruşu gözlenmedi.

**Kabul.** Zaman aynıyken register içeriği değiştiyse etiketleri ve değişiklik
işaretlerini yenileyin. İlerleme olmadan aynı veriyi tekrar okumak mevcut
işaretleri silmemeli. Kalıcı testte A7, D7, PC ve SR değişimini, yığın başlangıcı
ile A7'nin tutarlılığını ve ikinci okumayı doğrulayın.

## Diğer kontroller

- Worker komutları sırayla işliyor. Oturum kurulmadan debug okuması reddediliyor.
  Yerel `emu/snapshot.py` içinde geri yükleme sırasında SR yazılıyor.
  Erken SR okumasına ulaşan bir istek sırası bulmadım.
- Baseline, açık izin, geçici +Drive, canonical DDR, 256 bayt ve sayfa
  kontrolleri incelendi. Debug işlemlerinde yazma komutu bulunmuyor.
- Qt offscreen üzerinde ana panel ve debugger ayrı sentetik oturumlarla aynı
  anda çalışırken ana pencereyi kapattım. İki oturum da durdu ve pencere kapandı.
- Tek komut ilerletme ve breakpoint desteğini kapalı tutmak yerinde. Mevcut
  zamanlayıcı döngüsünde komut düzeyinde devamlılık doğrulanmış değil.
  Uygulama raporundaki geçici ölçüm kodu depoda yok, ölçümleri tekrarlamadım.

## Test sonuçları ve kapsam

| Kontrol | Sonuç |
| --- | --- |
| Python 3.12.14, Qt offscreen, adapter, debugger, worker, session ve desktop | 100 test, 70 geçti, 30 atlandı |
| Sabitlenmiş P01 runtime ile test_worker.py | 20 geçti, kendisini yeniden çağıran test atlandı. Üstteki RuntimeRun ile örtüşüyor |
| İzole OS 1.13, DebuggerStock | İlk koşuda 2 geçti, 2 başarısız. Başarısız ikisi tek başlarına ikinci koşuda geçti |
| Ruff lint ve format | İncelenen 9 Python dosyası geçti |
| Çalışma ağacı denetimi | 99 dosya, ret yok |

İlk koşuda `test_hung_worker_and_cancelled_boot` ve
`test_inspection_leaves_the_guest_unchanged` başarısız oldu. Aynı sırada
R1 için ayrı oturum açtım. [tearDown](../../tests/integration/test_debugger.py#L362)
tüm geçici worker dizinlerini karşılaştırdığı için oturumlar birbirini
etkilemiş olabilir. İlk çıktı test adlarıyla sınırlandığı için kesin neden
belirlenemedi. İki test başka bir oturum başlatılmadan 157,7 saniyede geçti.
Kalıcı testlerin yalnızca kendi açtıkları oturumların temizliğini denetlemesi
bu belirsizliği azaltır.

Stok karşılaştırmasında iki oturumda da dört kontrol noktasında register,
64 bayt yığın, LCD, PCM ve durum okundu. Birinde ek okumalar yapıldı.
Sonuçlar bu programda eşleşti. Bu deney tüm olası yürütmeler için kanıt
sağlamıyor. R1 ve R2 mevcut testlerin kapsamadığı ayrı senaryolardır.

Tam proje test paketi bu incelemede çalıştırılmadı. Git geçmişi ve indeks
erişilemedi. Ek deneyler geçici ortamlarda yapıldı. Üretim kodu ve kalıcı
testler değiştirilmedi.

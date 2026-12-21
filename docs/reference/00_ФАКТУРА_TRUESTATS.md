# MVD · 00 — ФАКТУРА TRUESTATS API (проверено живыми запросами 06.12.2026)

Всё ниже — **не из документации, а из реальных ответов** вашего кабинета.
Сырые ответы: `mvd/data/raw/truestats/probe_*/`, разобранные: `mvd/data/probe/*.json`.
Клиент: `mvd/tools/ts_client.py`. Зонд: `mvd/tools/probe_step0.py`. Запросов потрачено: **10 из 10 000 суточных**.

---

## 1. Подключение — исправлено по факту

| Параметр | Факт |
|---|---|
| **Базовый URL** | **`https://api.truestats.ru`** — БЕЗ `/api/public`. Варианты `/api/public/...` и `/api/...` дают **404**. `/api/public/doc` — только страница документации |
| Авторизация | заголовок `X-Api-Token`, токен рабочий, права — чтение |
| Токен | лежит в `secrets/truestats.env` (chmod 600), в чат/логи не выводится |
| Лимиты | 60 запросов/мин, 10 000/сутки **на токен**; 429 + `Retry-After` |
| Троттл в клиенте | базовый шаг 1.05 с, при 429 подъём до `Retry-After`, затем плавный спуск; суточный счётчик-бюджет |

## 2. Ваш кабинет TrueStats — 10 аккаунтов, ОДИН токен на всё

| accountType | Площадка | Аккаунты (id · имя) |
|---|---|---|
| **1** | Ozon | `10314` Monill · `10720` Boom club · `10721` Viotex ozon · `31434` VV Viola Ozon |
| **0** | Wildberries | `10719` MONILL WB · `10783` Boom Сlub · `22213` Prosto Spi · `11320` VV Viola ВБ · `18179` ТД Виотекс |
| **2** | Яндекс Маркет | `28798` Monill YM |

**Это шире, чем Nexora:** там было 3 Ozon + 3 WB + 1 ЯМ. В TrueStats дополнительно есть
**VV Viola (Ozon + WB)**, **Prosto Spi (WB)**, **ТД Виотекс (WB)** — то есть 4 Ozon + 5 WB + 1 ЯМ.

**Юрлица (5):** ООО «ТРЕМТЕКС», ООО «ДЕТСКИЙ БУМ», ООО «ТД»ВИОТЕКС", ИП Баранова Ольга Николаевна, ООО «ТЕКСТИЛЬ ТРЕНД».
→ Управленческий свод можно строить **по юрлицам**, а не только по кабинетам.

**Коды площадок подтверждены фасетами: `0=WB, 1=Ozon, 2=YM`.** Конфликт в описании фильтров РНП
(«1=WB, 0=Ozon») остаётся подозрением — при подключении РНП сверим отдельно.

## 3. Глубина истории — главный выигрыш

```
facets.date.minDate = 2025-04-15      ← ~20 месяцев истории
facets.date.maxDate = 2026-12-04
latestReportDetailedDate = 2026-12-04
earliestPreliminaryDate  = 2026-11-30  (предварительные данные текущей недели)
```
Против Ozon `/v1/analytics/data`: история **3 месяца**, 50 запросов/сутки.
В Nexora `ads` = 161 строка за 22–28.11, `funnel` с 01.08. **TrueStats даёт историю с апреля 2025.**

**Справочники:** 7 брендов (Boom Club, MONILL, Prosto Spi, Viotex, VLT Viotex, VV Viola, Виотекс),
73 категории, **37 пользовательских групп** (`manual`): «Monill Ozon Ost», «Monill Ozon Sliv», «Viotex Sliv»,
«БГУ», «Бум Клаб кулирка», «Велюры», «Демисезон», «Все товары кроме Штиль», «Детский Бум без Виотекса и КПБ»…
→ **Это готовый каркас сегментации**, его надо использовать, а не изобретать свой.
`deliveryMethods`: `FBO`, `FBS` (подпись **«FBS/DBS»** — DBS входит в FBS).

## 4. Готовность данных (`GET /v1/data-readiness`) — честно, по каждому аккаунту

Типы: `ozon_adv`, `ozon_report`, `wb_report`, `ym_report`, `ym_netting_payments`, `ym_service_cost`.
На 06.12: всё `complete` с `lastDataDate=2026-12-04`, **кроме ЯМ**:
`28798 ym_netting_payments = incomplete (02.12)`, `28798 ym_service_cost = incomplete (lastDataDate=null)`.
→ В UI это отдельный бейдж «данные доливаются», **не прочерк и не ноль**.

## 5. Каталог метрик — 65 штук (`GET /product-metrics`)

Полный список slug: `mvd/data/probe/03_product_metrics.json`. Что важно для вас:

**Прибыль и экономика:** `profit` (Чистая прибыль), `profitWithoutExpense`, `profitability` (Марж-ть),
`marginalityWithoutExpense`, `roi`, `averageProfitPerPiece`, `gmroi`, **`gmroiYear` (годовой GMROI)**,
`capitalizationByCost`, `capitalizationByPrice`, `userWarehouseCapitalizationByCost`.

**Оборачиваемость:** `salesTurnover` (Дн.), `ordersTurnover` (Дн.) — **уже есть в TS**, не надо изобретать.

**ABC:** `profitAbc` (по чистой прибыли), `realisationAbc` (по выручке) — А=80%, В=15%, С=5%.

**Реклама — 4 разных ДРР:** `drr`, `drrBonus` (бонусы), `drrSum` (общая), `drrz` (Реклама/ДРРз)
+ `advertisingExpense`, `advertisingExpenseBonus`, `advertisingExpenseSum`.
→ Вот где «TS показывает не так, как надо»: **надо явно выбрать, какой ДРР ваш**, и зафиксировать базу.

**Цены и СПП:** `averagePriceBeforeSPP`, `averagePriceAfterSPP`, `realisation`, `sales`, `orders`, `orderPrice`.

**Остатки — 4 корзины:** `stockBalanceInWh`, `userWarehouseStockBalance`,
`stockBalanceInWayToClient`, `stockBalanceInWayFromClient` (+ `stockBalance`, `stockBalanceOverall`).

**Выкуп/возвраты:** `averageRedemption` (%), `returns` (₽), `refunds` (шт), `rejectionsAndReturns`,
`returnsCount`, `salesCount`, `totalSales`, `ordersCount`.

**Расходы:** `commission`, `nominalCommission`, `commissionAcquiring`, `logistics`, `averageLogisticsCost`,
`storage`, `acceptanceSum` (плат. приёмка), `fines`, `otherDeduction`, `expense` (операционные),
`tax`, `taxBase`, `costOfSales`, `cost` (средняя себестоимость).

**WB-специфика:** `wbFinalReward`, `wbCompensationAmount` (Скидка МП), `compensationWithoutPoints`.

**Самовыкупы:** `selfBuyoutQty`, `selfBuyoutAmount` (+ в ответах `selfBuyoutCashback`, `selfBuyoutProfitAdjustment`).

### ⚠️ ЧЕГО В TRUESTATS НЕТ — проверено поиском по всем 65 slug
```
просмотры · переходы в карточку · корзины · сессии · CTR · конверсия карточки ·
показы · позиции в поиске · рейтинг · отзывы   →  НЕТ НИЧЕГО
```
**Вывод: ваш план «дополнительно тянуть аналитику из кабинетов» — не опция, а обязательная часть.**
Воронку (просмотры → карточка → корзина → заказ) можно построить только из API площадок
(Ozon `/v1/analytics/data`, WB `/v1/analytics/nm-report` и т.п.). Это отдельный слой MVD.

## 6. Реальные ответы шире каталога (спека их не описывает вообще)

| Ручка | Факт |
|---|---|
| `POST /reporting/aggregated-view/day` | ключи `result / accountIdsFilter / summary / financialMod / columns`; **79 колонок** в строке |
| `POST /reporting/main/stats` | KPI-словарь, **есть поля, которых нет в agg**: `fbsStockBalance`, `fbsCapitalizationByCost`, `compensationPoints`, `compensationPointsOzon`, `compensationPointsYm`, **`lamodaCoupon`**, `commissionDiscount`, `marginalityWithoutExpense` + доли `*Share` (commissionShare, costOfSalesShare, taxShare, finesShare, expensesShare, otherDeductionShare, acceptanceSumShare, compensationShare) |
| `POST /reporting/main/products` | `byProduct` (**105 колонок**), `pagination{total,page,limit}`, `topFiveProducts`, **`revenueStructure`**, `stats`, `total`, `financialMod`, `fromCache`. Всего артикулов: **2 987**, страница = 50 |
| `POST /reporting/main/widgets` | `topWidgets[]` (тип `profitableProducts` и др., с `dynamic` — прирост к периоду сравнения), `revenueStructure` |

**`lamodaCoupon` ⇒ в TrueStats есть ещё и Ламода**, хотя фасет `accountTypes` отдаёт только 0/1/2. Уточнить.

**Полезное в строке товара, чего нет в каталоге метрик:**
`hasMultipleSizes`, `sizesCount`, `name`, `image`, `link`, `brand`, `category`, `accountName`, `accountId`,
`accountType`, `articleLabel`, `isLinkable`, **`groupId`, `groupName`**, `comments_count`, `customMetrics`,
`profitFin`, `cumulative_profit`, `cumulative_realisation`, `avgCapByCost`, `avgCapByPrice`,
`positiveTotalProfitShare`, `shareInTotalProfit`, `otherExpense`.
→ **Картинка и ссылка на товар приходят прямо из API** — для красивых карточек в UI ничего парсить не надо.

**`revenueStructure`** = готовый мост P&L: `realisation → wbCompensationAmount → sales → directExpensesSum /
directExpenses → grossMargin → expense → operatingIncome → tax → profit`. Берём как каркас водопада.

## 7. ЛОВУШКИ, которые обязан учитывать парсер (найдены на живых данных)

1. **🔴 Остатки нельзя суммировать по дням.** За 7 дней `agg.summary.stockBalance = 532 378`,
   а KPI `stockBalance = 75 253`. 532 378 = сумма дневных остатков (76 054 × 7).
   Остаток — **запас (stock), а не поток (flow)**. Для периода берём значение на конец периода
   (или среднее для GMROI), **никогда сумму**. То же касается капитализации.
2. **🔴 Проценты и средние не агрегируются суммой/средним арифметическим.** `averageRedemption`,
   `profitability`, `roi`, `drr*`, `averagePrice*`, `cost`, `averageProfitPerPiece` — только
   **взвешенный пересчёт из базовых величин** (это же требование есть в `СТРАТЕГИЯ_МУЛЬТИПЛОЩАДКИ.md` §2).
3. **🔴 `"-"` вместо числа.** В `agg.summary` строку `"-"` получают 11 полей: `date`,
   `selfBuyoutProfitAdjustment`, `averageNumberOfSalesPerDay`, `averageNumberOfOrdersPerDay`,
   `logisticsShare`, `storageShare`, `stockBalanceOverall`, `salesTurnover`, `ordersTurnover`,
   `loyaltyDiscount`, `feeBenefitDiscount`. Парсер обязан мапить `"-" → None`, а не в 0 и не в строку.
4. **🟠 Часть метрик агрегат не считает за период:** `gmroi = null`, `salesTurnover = "-"` в summary,
   но KPI даёт `gmroi = 3.83`, `salesTurnover = 55.44`. Источник этих метрик — = KPI-ручка, не сумма дней.
5. **🟠 Типы плавают:** `avgCapByCost` приходит **строкой** `"963167.857142857142"`, рядом числа float.
   `toTransfer` бывает `null`. Приведение типов — централизованно, по словарю метрик.
6. **🟠 Округление:** `agg.summary` даёт полную точность (`profitability 7.9878358891372665`),
   KPI округляет до 2 знаков (`7.99`). Суммы совпадают (`realisation`, `sales`, `commission`,
   `advertisingExpenseSum`, `ordersCount`, `totalSales` — идентичны). **Контрольное тождество выполняется**,
   расхождения только в округлении → сравниваем с допуском 0.01, а не «в лоб».
7. **🔴 «Неопознанный товар» — это не мусор, это 20% прибыли.** В `topFiveProducts` первая строка:
   `article="0"`, `name="Неопознанный товар (Ozon)"`, `profit = 979 456,60 ₽`, `shareInTotalProfit = 20,33%`.
   Синтетическая корзина несопоставленных начислений. **Её нельзя прятать** — показываем отдельной строкой
   и ведём работу по сопоставлению (иначе вся аналитика по моделям врёт на 20%).
8. **🟠 `customMetrics`** — в вашем кабинете уже настроены 4 пользовательские метрики:
   `customMetric4364 = 18.05`, `customMetric4354 = 22.74`, `customMetric4353 = 0.23`, `customMetric163 = 63.16`.
   **Ручки справочника пользовательских метрик в публичной спеке НЕТ** → нужны их названия/формулы от вас
   (или снимок из интерфейса TS), иначе будем показывать безымянные числа.

## 8. Живой срез за 28.11–04.12.2026 (7 дней, все 10 аккаунтов)

| Метрика | Значение |
|---|---|
| Реализация | **60 300 716,45 ₽** |
| Продажи (выкуп) | 22 304 014,73 ₽ |
| Заказы | 27 061 шт / 192 141 960,88 ₽ |
| Чистая прибыль | **4 816 722,26 ₽** |
| Маржинальность | 7,99 % |
| ROI | 31,38 % |
| ДРР (общий) | 7,90 % |
| Процент выкупа | 44,56 % |
| Реклама (всего) | 4 763 193,57 ₽ |
| Комиссия | 26 507 818,92 ₽ |
| Логистика | 4 771 300,79 ₽ |
| Остаток (на конец) | 75 253 шт |
| GMROI | 3,83 % · годовой 152,41 % |
| Оборачиваемость по продажам | 55,44 дн. |
| Артикулов в кабинете | 2 987 |

Это готовый материал для первого экрана MVD на **реальных**, а не выдуманных цифрах.

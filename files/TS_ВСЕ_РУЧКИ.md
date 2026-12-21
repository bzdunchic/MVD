# TrueStats Public API — инвентарь всех 238 операций (OpenAPI 3.1.0)

Базовый URL (проверено): `https://api.truestats.ru` · авторизация `X-Api-Token` · 60/мин, 10 000/сутки


## Складские операции (16)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/warehouse/operation` | Создать операцию склада | WarehouseOperationCreateDto | — |
| GET | `/warehouse/operation/article/filter-aggregation` | Получить данные для фильтров warehouse артикулов <br>query: notEmpty | — | ArticleFilterAggregationDto |
| POST | `/warehouse/operation/article/list` | Получить список warehouse артикулов для операций (v2) | ArticleListRequestDto | ArticleListResponseDto |
| DELETE | `/warehouse/operation/batch` | Массовое удаление операций склада | BatchDeleteOperationRequestDto | — |
| PATCH | `/warehouse/operation/batch` | Массовые действия над операциями склада | BatchOperationRequestDto | BatchOperationResponseDto |
| POST | `/warehouse/operation/export` | Запустить экспорт складских операций | WarehouseOperationsExportRequestDto | WarehouseExportResponseDto |
| POST | `/warehouse/operation/facets` | Получить фасеты операций склада | WarehouseOperationFacetsRequestDto | WarehouseOperationFacetsResponseDto |
| GET | `/warehouse/operation/filter-aggregation` | Получить данные для фильтров операций | — | WarehouseOperationFilterAggregationDto |
| POST | `/warehouse/operation/import` | Парсинг артикулов из файла | — | WarehouseOperationImportResponseDto |
| POST | `/warehouse/operation/list` | Получить список операций склада | WarehouseOperationListRequestDto | WarehouseOperationListResponseDto |
| GET | `/warehouse/operation/{id}` | Получение информации об операции склада <br>query: id | — | WarehouseOperationDetailDto |
| PUT | `/warehouse/operation/{id}` | Редактировать операцию склада <br>query: id | WarehouseOperationUpdateDto | WarehouseOperationDto |
| DELETE | `/warehouse/operation/{id}` | Удалить операцию склада <br>query: id | — | — |
| POST | `/warehouse/operation/{id}/export` | Запустить экспорт позиций складской операции <br>query: id | — | WarehouseExportResponseDto |
| POST | `/warehouse/operation/{id}/financial-operations` | Связать финансовые операции со складской операцией <br>query: id | LinkFinancialOperationsRequestDto | — |
| POST | `/warehouse/operation/{id}/recalculate-costs` | Пересчитать себестоимость позиций операции <br>query: id | RecalculateOperationCostsRequestDto | — |

## Склады и остатки (30)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/stock-history` | Получение истории остатков (общий режим) | — | StockHistoryResponseDto |
| GET | `/stock-history/filter-aggregation/{nmId}` | Получение фильтров для товара <br>query: nmId, dateFrom, dateTo, bySize, accountId | — | StockHistoryFilterAggregationDto |
| POST | `/stock-history/{nmId}` | Получение истории остатков по товару <br>query: nmId, mode | — | StockHistoryResponseDto |
| GET | `/stock/daily-export` | Ежедневная выгрузка остатков: ссылка на файл | — | — |
| GET | `/stock/daily-export/download` | Скачивание CSV ежедневной выгрузки остатков | — | — |
| POST | `/warehouse/history` | История остатков (таблица/тепловая карта) | — | StockHistoryTableResponseDto |
| POST | `/warehouse/history/export` | Экспорт истории остатков (CSV) | — | — |
| POST | `/warehouse/history/facets` | Фасеты фильтров истории остатков | — | StockHistoryFacetsResponseDto |
| POST | `/warehouse/my/distribution/categories` | Получить распределение остатков по категориям | MyWarehousesFiltersRequestDto | MyWarehousesCategoryDistributionResponseDto |
| POST | `/warehouse/my/distribution/warehouses` | Получить распределение остатков по складам | MyWarehousesFiltersRequestDto | MyWarehousesWarehouseDistributionResponseDto |
| POST | `/warehouse/my/dynamics` | Получить динамику складских остатков | MyWarehousesFiltersRequestDto | MyWarehousesDynamicsResponseDto |
| POST | `/warehouse/my/facets` | Получить фасеты вкладки «Мои склады» | MyWarehousesFiltersRequestDto | MyWarehousesFacetsResponseDto |
| POST | `/warehouse/my/meta` | Получить метаданные истории складских остатков | MyWarehousesFiltersRequestDto | MyWarehousesMetaResponseDto |
| POST | `/warehouse/my/operations/preview` | Получить превью последних операций | MyWarehousesFiltersRequestDto | MyWarehousesOperationsPreviewResponseDto |
| POST | `/warehouse/my/summary` | Получить сводку складских остатков | MyWarehousesFiltersRequestDto | MyWarehousesSummaryResponseDto |
| POST | `/warehouse/my/warehouses` | Получить таблицу собственных складов | MyWarehousesFiltersRequestDto | MyWarehousesListResponseDto |
| POST | `/warehouse/my/widgets/in-transit` | Получить виджет поставок в пути | MyWarehousesFiltersRequestDto | MyWarehousesInTransitWidgetResponseDto |
| POST | `/warehouse/my/widgets/transfers` | Получить виджет перемещений за период | MyWarehousesFiltersRequestDto | MyWarehousesTransfersWidgetResponseDto |
| POST | `/warehouse/stock-balance` | Получение остатков на складах по размерам | StockBalanceRequestDto | StockBalanceBySizeResponseDto |
| POST | `/warehouse/stock-balance/by-article` | Получение остатков на складах по артикулам | StockBalanceRequestDto | StockBalanceByArticleResponseDto |
| POST | `/warehouse/stock-balance/export` | Экспорт остатков склада в XLSX | StockBalanceExportRequestDto | — |
| POST | `/warehouse/stock-balance/facets` | Получение фасетов остатков на складах | WarehouseStockBalanceFacetsRequestDto | WarehouseStockBalanceFacetsResponseDto |
| GET | `/warehouse/stock-balance/filter-aggregation` | Получение фильтров для остатков на складах <br>query: warehouseIds[] | — | StockBalanceFilterAggregationDto |
| POST | `/warehouse/stock-balance/v2` | Получение остатков по складам V2 | StockBalanceV2RequestDto | StockBalanceV2ResponseDto |
| POST | `/warehouse/stock-balance/v2/transit-details` | Детализация транзита по артикулу (тултип) V2 | StockBalanceV2TransitDetailsRequestDto | StockBalanceV2TransitDetailsResponseDto |
| POST | `/warehouse/stock-balance/v2/warehouses` | Получение шапки (списка складов) для остатков V2 | StockBalanceV2WarehousesRequestDto | StockBalanceV2WarehousesResponseDto |
| GET | `/warehouse/stock-settings` | Настройка складов расчёта остатков | — | — |
| PUT | `/warehouse/stock-settings` | Обновить набор выключенных складов | — | — |
| POST | `/warehouse/{id}/stock-balance` | Получение остатков на складе по размерам <br>query: id | StockBalanceRequestDto | StockBalanceBySizeResponseDto |
| POST | `/warehouse/{id}/stock-balance/by-article` | Получение остатков на конкретном складе <br>query: id | StockBalanceByArticleSortRequestDto | — |

## Себестоимость (8)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/income/cost-filter-values` | Получить доступные значения фильтров для страницы себестоимости (legac | — | — |
| POST | `/income/cost/set-from-xls` | Импорт себестоимости из XLS/XLSX (синхронный, legacy) | — | — |
| POST | `/income/costs` | Сохранить значения себестоимости и фулфилмента | — | — |
| POST | `/income/export` | Запустить экспорт себестоимости в Excel | IncomeCostExportRequestDto | IncomeCostExportResponseDto |
| POST | `/income/facets` | Получить доступные значения фильтров для раздела «Себестоимость» | IncomeFacetsRequestDto | IncomeFacetsResponseDto |
| POST | `/income/import` | Импорт себестоимости из Excel файла | — | — |
| GET | `/income/list` | Список себестоимости без параметров (устаревший) <br>query: deliveryMethod, emptyOnlyDeliveryMethods[] | — | — |
| POST | `/income/list` | Список артикулов с себестоимостью и фулфилментом | — | — |

## Сводный отчёт и P&L (4)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/report/detalization` | Детализация агрегированных данных (компенсации, комиссии, логистика и  | ReportDetalizationRequestDto | — |
| POST | `/report/pnl/export` | Запустить фоновый экспорт P&L отчёта в Excel | PnlReportExportRequestDto | ReportExportResponseDto |
| POST | `/report/pnl/v2` | Получить отчёт P&L (Profit & Loss) V2 <br>query: xls | PnlReportV2RequestDto | — |
| POST | `/report/v2` | Сводный отчёт V2 <br>query: xls | — | — |

## РНП — Настройки (9)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/rnp/article` | Список артикулов РНП <br>query: page, limit, withSales | — | — |
| POST | `/rnp/article` | Добавить артикулы в РНП | — | — |
| DELETE | `/rnp/article` | Удалить артикулы из РНП | — | — |
| GET | `/rnp/settings/operational-expenses` | Получить настройку учёта операционных расходов в прогнозных метриках | — | OperationalExpensesSettingsResponseDto |
| PUT | `/rnp/settings/operational-expenses` | Изменить настройку учёта операционных расходов в прогнозных метриках | OperationalExpensesSettingsUpdateDto | OperationalExpensesSettingsResponseDto |
| GET | `/rnp/settings/other-deductions` | Получить настройку учёта прочих удержаний в прогнозных метриках | — | OtherDeductionsSettingsResponseDto |
| PUT | `/rnp/settings/other-deductions` | Изменить настройку учёта прочих удержаний в прогнозных метриках | OtherDeductionsSettingsUpdateDto | OtherDeductionsSettingsResponseDto |
| GET | `/rnp/settings/retrospective-period` | Получить настройку периода ретроспективы для прогнозных метрик РНП | — | RetrospectivePeriodResponseDto |
| PUT | `/rnp/settings/retrospective-period` | Изменить период ретроспективы для прогнозных метрик РНП | RetrospectivePeriodUpdateDto | RetrospectivePeriodResponseDto |

## РНП — Импорт (2)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/rnp-import/import` | Импорт данных РНП из Excel файла | — | — |
| POST | `/rnp-import/template` | Скачать шаблон Excel для импорта данных РНП | — | — |

## РНП — Отчёт (14)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/rnp-report/v2` | Данные РНП по артикулам (v2) <br>query: export, xls | RnpReportRequestDto | RnpReportV2ResponseDto |
| GET | `/rnp-report/v2/filter-values` | Данные для фильтров РНП (v2) | — | RnpFilterValuesDto |
| POST | `/rnp-report/v2/grouped` | Сводная РНП по разрезам | RnpGroupedReportRequestDto | RnpGroupedReportResponseDto |
| POST | `/rnp-report/v2/grouped/comments` | Количество комментариев по группам сводной РНП | RnpGroupedCommentsRequestDto | RnpGroupedCommentsResponseDto |
| POST | `/rnp-report/v2/grouped/export` | Запустить фоновую xlsx-выгрузку сводной РНП по разрезам | RnpGroupedExportRequestDto | RnpExportResponseDto |
| POST | `/rnp-report/v2/grouped/stock-detail` | Детализация остатков по складам для строки сводной РНП | RnpGroupedStockDetailRequestDto | RnpGroupedStockDetailResponseDto |
| POST | `/rnp-report/v2/heat-map` | Тепловая карта РНП v2 (несколько метрик) | RnpHeatMapV2RequestDto | RnpHeatMapV2ResponseDto |
| POST | `/rnp-report/v2/summary` | Сводные данные РНП (v2) <br>query: export, xls | RnpSummaryRequestDto | — |
| POST | `/rnp-report/v2/totals` | Сводные totals РНП по артикулам (v2) | RnpReportTotalsRequestDto | RnpReportTotalsResponseDto |
| POST | `/rnp/article/stock-detail` | Детализация остатков по складам для артикула | RnpStockDetailRequestDto | RnpStockDetailResponseDto |
| PUT | `/rnp/plan-data` | Ввод плановых значений РНП по артикулу и дате | — | — |
| GET | `/rnp/report-status` | Статус генерации РНП-отчёта | — | RnpReportStatusDto |
| GET | `/rnp/sync-status` | Агрегированный статус intraday-прогона РНП по текущему пользователю за | — | RnpSyncStatusDto |
| PUT | `/rnp/user-data` | Ручной ввод фактических данных РНП по артикулу и дате | — | — |

## Склады — справочник и настройки (14)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/warehouse` | Получение списка складов <br>query: page, limit, sort, direction, marketplace-only, user-only, platforms, search | — | WarehousePaginationDto |
| POST | `/warehouse` | Создание пользовательского склада | WarehouseCreateDto | — |
| GET | `/warehouse/article-mapping` | Список маппинга артикулов склада <br>query: page, limit, vendorCodes[], sizes[], accounts[], sort[], bySize | — | — |
| GET | `/warehouse/article-mapping/export` | Экспорт маппинга артикулов в XLSX <br>query: vendorCodes[], sizes[], accounts[], bySize | — | — |
| GET | `/warehouse/article-mapping/filter-aggregation` | Получение доступных значений фильтров маппинга артикулов | — | FilterAggregationDto |
| POST | `/warehouse/article-mapping/import` | Импорт маппинга артикулов из XLSX | — | — |
| GET | `/warehouse/settings/accounts` | Получить настройки складов для всех аккаунтов | — | — |
| PUT | `/warehouse/settings/accounts` | Массовое обновление настроек складов для аккаунтов | SaveWarehouseAccountSettingsBulkDto | — |
| GET | `/warehouse/stock-balance/v2/settings` | Получить настройки колонок остатков | — | StockBalanceColumnSettingsDto |
| PUT | `/warehouse/stock-balance/v2/settings` | Обновить настройки колонок остатков | StockBalanceColumnSettingsUpdateDto | StockBalanceColumnSettingsDto |
| GET | `/warehouse/user` | Получение пользовательских складов | — | — |
| GET | `/warehouse/{id}` | Получение склада по ID <br>query: id | — | WarehouseDetailDto |
| PUT | `/warehouse/{id}` | Обновление склада <br>query: id | WarehouseUpdateDto | WarehouseDto |
| DELETE | `/warehouse/{id}` | Удаление склада <br>query: id | — | — |

## РНП (1)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/rnp/article/import-from-report` | Импорт артикулов РНП из xlsx-файла отчёта | — | — |

## Оцифровка — отчёты (15)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/reporting/aggregated-view/day` | Агрегированный вид по дням | DayAggregatedViewRequestDto | AggregatedViewResponseDto |
| POST | `/reporting/aggregated-view/day/export` | Запустить фоновый экспорт агрегированного вида по дням в Excel | DayAggregatedViewExportRequestDto | ReportExportResponseDto |
| POST | `/reporting/aggregated-view/month` | Агрегированный вид по месяцам | MonthAggregatedViewRequestDto | AggregatedViewResponseDto |
| POST | `/reporting/aggregated-view/month/export` | Запустить фоновый экспорт агрегированного вида по месяцам в Excel | MonthAggregatedViewExportRequestDto | ReportExportResponseDto |
| POST | `/reporting/aggregated-view/week` | Агрегированный вид по неделям | WeekAggregatedViewRequestDto | AggregatedViewResponseDto |
| POST | `/reporting/aggregated-view/week/export` | Запустить фоновый экспорт агрегированного вида по неделям в Excel | WeekAggregatedViewExportRequestDto | ReportExportResponseDto |
| POST | `/reporting/facets` | Доступные значения фасетных фильтров (аккаунты, бренды, категории, арт | FacetsRequestDto | FacetsResponseDto |
| POST | `/reporting/main` | Основной отчёт с данными по товарам, статистике и выручке | — | — |
| POST | `/reporting/main/articles/dynamics` | Дневная динамика по артикулам текущей страницы таблицы (мини-графики) | ArticleDynamicsRequestDto | ArticlesDynamicsResponseDto |
| POST | `/reporting/main/chart` | Получение данных графика для основного отчёта | — | — |
| POST | `/reporting/main/products` | Таблица товаров страницы оцифровки с пользовательской группировкой | — | ProductsReportingResponseDto |
| POST | `/reporting/main/products/export` | Запустить фоновый экспорт таблицы товаров оцифровки в xlsx | — | ReportExportResponseDto |
| POST | `/reporting/main/products/sizes` | Размерные строки для карточек таблицы товаров оцифровки | — | ProductSizesResponseDto |
| POST | `/reporting/main/stats` | KPI-виджеты страницы оцифровки (независимы от группировки таблицы) | — | StatsReportingResponseDto |
| POST | `/reporting/main/widgets` | TOP-виджеты и структура выручки главного экрана оцифровки | MainWidgetsRequestDto | MainWidgetsResponseDto |

## Финансы — счета (6)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/v1/operation/bill` | Создать счёт | BillCreateRequestDto | — |
| GET | `/v1/operation/bill/balance` | Получить балансы счетов <br>query: bills[], legalEntities[] | — | BillBalanceResponseDto |
| POST | `/v1/operation/bill/export` | Экспорт счетов в Excel | BillExportRequestDto | — |
| POST | `/v1/operation/bill/list` | Получить список счетов | BillListRequestDto | — |
| PUT | `/v1/operation/bill/{id}` | Редактировать счёт <br>query: id | BillUpdateRequestDto | BillDto |
| DELETE | `/v1/operation/bill/{id}` | Удалить счёт <br>query: id | — | — |

## Финансы — контрагенты (6)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/v1/operation/counterparty` | Создать контрагента | CounterpartyCreateRequestDto | — |
| POST | `/v1/operation/counterparty/export` | Экспорт контрагентов в Excel | CounterpartyExportRequestDto | — |
| POST | `/v1/operation/counterparty/list` | Получить список контрагентов | CounterpartyListRequestDto | — |
| GET | `/v1/operation/counterparty/{id}` | Получить карточку контрагента <br>query: id | — | CounterpartyDetailDto |
| PUT | `/v1/operation/counterparty/{id}` | Редактировать контрагента <br>query: id | CounterpartyUpdateRequestDto | CounterpartyDto |
| DELETE | `/v1/operation/counterparty/{id}` | Удалить контрагента <br>query: id | — | — |

## Финансы — операции (17)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/v1/operation` | Создать операцию | OperationCreateRequestDto | — |
| PUT | `/v1/operation/bulk` | Массовое редактирование операций | OperationBulkEditRequestDto | — |
| DELETE | `/v1/operation/bulk` | Массовое удаление операций | OperationBulkDeleteRequestDto | — |
| PUT | `/v1/operation/category` | Установить статью операции | OperationAddCategoryRequestDto | OperationDto |
| PUT | `/v1/operation/counterparty` | Установить контрагента операции | OperationAddCounterpartyRequestDto | OperationDto |
| GET | `/v1/operation/distribution-entities` | Получить сущности распределения | — | OperationDistributionEntitiesDto |
| POST | `/v1/operation/export` | Экспорт операций в Excel | OperationExportRequestDto | — |
| POST | `/v1/operation/filter-values` | Данные для фильтров списка операций | OperationFilterValuesRequestDto | OperationFilterValuesDto |
| POST | `/v1/operation/history/filter-values` | Данные для фильтров истории изменений операций | OperationHistoryFilterValuesRequestDto | OperationHistoryFilterValuesDto |
| POST | `/v1/operation/history/list` | Список истории изменений операций | OperationHistoryListRequestDto | OperationHistoryListDto |
| POST | `/v1/operation/list` | Получить список операций | OperationListRequestDto | — |
| GET | `/v1/operation/settings` | Получить настройки операций | — | FinanceUserSettingsDto |
| PUT | `/v1/operation/settings` | Обновить настройки операций | OperationUserSettingsUpdateRequestDto | FinanceUserSettingsDto |
| PUT | `/v1/operation/{id}` | Редактировать операцию <br>query: id | OperationUpdateRequestDto | OperationDto |
| DELETE | `/v1/operation/{id}` | Удалить операцию <br>query: id | — | — |
| PATCH | `/v1/operation/{id}/confirm` | Подтвердить / отменить подтверждение операции <br>query: id | OperationConfirmRequestDto | OperationDto |
| PUT | `/v1/operation/{operationId}/distribution` | Добавить распределение к операции <br>query: id, operationId | OperationDistributionDto | OperationDto |

## Финансы — статьи (10)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/v1/operation/category` | Создать статью | OperationCategoryCreateRequestDto | — |
| POST | `/v1/operation/category-group` | Создать группу статей | OperationCategoryGroupCreateRequestDto | — |
| POST | `/v1/operation/category-group/list` | Получить список групп статей | OperationCategoryGroupListRequestDto | — |
| GET | `/v1/operation/category-group/{id}` | Получить состав группы статей <br>query: id | — | OperationCategoryGroupDetailDto |
| PUT | `/v1/operation/category-group/{id}` | Редактировать группу статей <br>query: id | OperationCategoryGroupUpdateRequestDto | OperationCategoryGroupDto |
| DELETE | `/v1/operation/category-group/{id}` | Удалить группу статей <br>query: id | — | — |
| POST | `/v1/operation/category/export` | Экспорт статей в Excel | OperationCategoryExportRequestDto | — |
| POST | `/v1/operation/category/list` | Получить список статей операций | OperationCategoryListRequestDto | — |
| PUT | `/v1/operation/category/{id}` | Редактировать статью <br>query: id | OperationCategoryUpdateRequestDto | OperationCategoryDto |
| DELETE | `/v1/operation/category/{id}` | Удалить статьи <br>query: id | — | — |

## Финансы — импорт операций (10)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/v1/operation/import/errors` | Получить активные ошибки импорта операций <br>query: page, limit, importType, billId | — | OperationImportErrorListResponseDto |
| POST | `/v1/operation/import/errors/clear` | Очистить активные ошибки импорта операций | OperationImportErrorClearRequestDto | — |
| GET | `/v1/operation/import/file/list` | Получить список файлов импорта <br>query: page, limit | — | OperationImportFileListResponseDto |
| POST | `/v1/operation/import/file/upload` | Загрузить файл для импорта | — | OperationImportFileInfoDto |
| GET | `/v1/operation/import/file/{id}` | Получить превью данных файла <br>query: id | — | — |
| POST | `/v1/operation/import/file/{id}` | Настроить маппинг колонок и запустить импорт <br>query: id | ConfigureImportRequestDto | — |
| DELETE | `/v1/operation/import/file/{id}` | Удалить файл импорта <br>query: id | — | — |
| POST | `/v1/operation/import/file/{id}/confirm` | Подтвердить счёт и запустить импорт выписки 1С <br>query: id | ConfirmBankStatementImportRequestDto | ConfirmBankStatementImportResponseDto |
| GET | `/v1/operation/import/template` | Скачать файл шаблона операций | — | — |
| GET | `/v1/operation/import/template/1c` | Скачать пример банковской выписки 1С | — | — |

## Финансы — ДДС (3)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/v1/cashflow/filter-values` | Данные для фильтров ДДС | CashFlowFilterValuesRequestDto | — |
| POST | `/v1/cashflow/payment-calendar` | Платёжный календарь | PaymentCalendarRequestDto | PaymentCalendarResponseDto |
| POST | `/v1/cashflow/report` | Получить отчёт CashFlow | CashFlowReportRequestDto | CashFlowReportResponseDto |

## Рекламные кампании (12)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/adv/campaigns` | Список рекламных кампаний с метриками <br>query: sort_by, sort_order | — | — |
| POST | `/adv/campaigns/chart` | Данные для графика | — | — |
| GET | `/adv/campaigns/filter-values` | Значения для фильтров модуля рекламных кампаний <br>query: date_from, date_to | — | AdvFilterValuesDto |
| POST | `/adv/campaigns/report` | Объединенный отчет по рекламным кампаниям | — | AdvCampaignReportDto |
| POST | `/adv/campaigns/summary` | Сводная таблица по дням | — | — |
| GET | `/adv/campaigns/{id}` | Детальная информация о рекламной кампании <br>query: id, date_from, date_to | — | — |
| POST | `/adv/campaigns/{id}/clusters` | Список поисковых кластеров кампании или детальная информация по класте <br>query: id | — | — |
| GET | `/adv/campaigns/{id}/filter-values` | Значения фильтров для конкретной рекламной кампании <br>query: id, date_from, date_to | — | AdvSingleCampaignFilterValuesDto |
| POST | `/adv/campaigns/{id}/full-report` | Полный отчет по рекламной кампании <br>query: id | — | AdvCampaignFullReportDto |
| GET | `/adv/campaigns/{id}/keywords` | Список ключевых слов кампании <br>query: id, date_from, date_to, page, limit | — | — |
| GET | `/adv/campaigns/{id}/keywords/{keyword}/daily` | Статистика по ключевому слову по дням <br>query: id, keyword, date_from, date_to | — | — |
| POST | `/adv/campaigns/{id}/total-report` | Краткий отчет по кампании (только totals) <br>query: xls, id | — | AdvCampaignTotalReportDto |

## Рекламные кампании Ozon (5)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/ozon-adv/campaigns/filter-values` | Значения для фильтров рекламных кампаний Ozon <br>query: date_from, date_to | — | OzonAdvFilterValuesDto |
| POST | `/ozon-adv/campaigns/report` | Объединенный отчет по рекламным кампаниям Ozon | — | OzonAdvCampaignReportDto |
| GET | `/ozon-adv/campaigns/{id}/filter-values` | Значения фильтров для конкретной кампании Ozon <br>query: id, date_from, date_to | — | OzonAdvSingleCampaignFilterValuesDto |
| POST | `/ozon-adv/campaigns/{id}/full-report` | Полный отчет по рекламной кампании Ozon <br>query: id | — | OzonAdvCampaignFullReportDto |
| POST | `/ozon-adv/campaigns/{id}/total-report` | Краткий отчет по кампании Ozon (только totals) <br>query: xls, id | — | OzonAdvCampaignTotalReportDto |

## Файлы (2)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/files/{id}/download` | Скачать файл по ID <br>query: id | — | — |
| GET | `/files/{id}/status` | Получить статус обработки файла по ID <br>query: id | — | FileStatusResponseDto |

## Самовыкупы (9)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/v1/self-buyout/facets` | Получить доступные значения фильтров раздела «Самовыкупы» | SelfBuyoutFacetsRequestDto | SelfBuyoutFacetsResponseDto |
| POST | `/v1/self-buyout/import` | Импорт самовыкупов из Excel | — | — |
| GET | `/v1/self-buyout/import/errors` | Список импортов самовыкупов (история загрузок и их ошибки) <br>query: page, limit, onlyWithErrors | — | SelfBuyoutImportListResponseDto |
| GET | `/v1/self-buyout/import/template` | Скачать шаблон импорта самовыкупов | — | — |
| POST | `/v1/self-buyout/records` | Создать запись самовыкупа | CreateSelfBuyoutRecordRequestDto | — |
| POST | `/v1/self-buyout/records/bulk-delete` | Массовое удаление записей самовыкупов (мягко) | BulkDeleteSelfBuyoutRecordsRequestDto | — |
| POST | `/v1/self-buyout/records/list` | Таблица записей самовыкупов | SelfBuyoutRecordsListRequestDto | SelfBuyoutRecordsResponseDto |
| PUT | `/v1/self-buyout/records/{id}` | Обновить запись самовыкупа <br>query: id | UpdateSelfBuyoutRecordRequestDto | SelfBuyoutRecordDto |
| DELETE | `/v1/self-buyout/records/{id}` | Удалить запись самовыкупа (мягко) <br>query: id | — | — |

## Метрики товаров (1)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/product-metrics` | Получить справочник метрик товаров <br>query: context | — | — |

## План-факт (20)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/plan-fact` | Создание нового плана с артикулами, баркодами и метриками | PlanCreateWithItemsRequestDto | — |
| POST | `/plan-fact/filter-aggregation` | Получение фильтров: артикулы, аккаунты, группы, бренды и категории из  | PlanFilterAggregationQueryDto | PlanFiltersResponseDto |
| POST | `/plan-fact/list` | Получение списка планов с пагинацией и фильтрацией | PlanListRequestDto | PlanListResponseDto |
| GET | `/plan-fact/metrics` | Каталог метрик, доступных для планирования в План-Факте | — | — |
| POST | `/plan-fact/period-facts` | Значения метрик по списку артикулов за произвольный период (для распре | PlanPeriodFactsRequestDto | PlanPeriodFactsResponseDto |
| GET | `/plan-fact/{planId}` | Получение плана по ID <br>query: planId | — | PlanListItemDto |
| DELETE | `/plan-fact/{planId}` | Удаление плана <br>query: planId | — | — |
| PATCH | `/plan-fact/{planId}` | Редактирование плана (название и период) <br>query: planId | PlanUpdateRequestDto | PlanResponseDto |
| POST | `/plan-fact/{planId}/daily-metric` | Фактические значения метрики по продуктам плана и агрегат planTotal по <br>query: planId | PlanDailyMetricRequestDto | PlanDailyMetricResponseDto |
| GET | `/plan-fact/{planId}/export` | Экспорт плана в XLSX <br>query: planId | — | — |
| POST | `/plan-fact/{planId}/goals` | Массовое обновление целей плана (матрица продукт × метрика) <br>query: planId | PlanGoalsSyncRequestDto | — |
| POST | `/plan-fact/{planId}/import` | Импорт продуктов и плановых значений из XLSX файла <br>query: planId | — | — |
| POST | `/plan-fact/{planId}/metrics` | Синхронизация метрик плана <br>query: planId | PlanMetricsSyncRequestDto | PlanResponseDto |
| PATCH | `/plan-fact/{planId}/pin` | Закрепить/открепить план <br>query: planId | — | PlanResponseDto |
| POST | `/plan-fact/{planId}/products` | Добавление продуктов в существующий план <br>query: planId | PlanAddProductsRequestDto | — |
| DELETE | `/plan-fact/{planId}/products/{productId}` | Удаление продукта из плана <br>query: planId, productId | — | — |
| POST | `/v2/plan-fact/distribute` | Предпросмотр распределения целевых значений по субъектам | PlanDistributeRequestDto | PlanDistributeResponseDto |
| POST | `/v2/plan-fact/list` | Получить список планов | PlanListRequestDto | PlanSubjectsListResponseDto |
| GET | `/v2/plan-fact/{planId}` | Получить план-факт по ID <br>query: planId | — | PlanWithSubjectsDto |
| POST | `/v2/plan-fact/{planId}/goals` | Массовое обновление целей плана на двух уровнях: общий план и субъекты <br>query: planId | PlanSubjectGoalsSyncRequestDto | — |

## Рекламные кампании Яндекс Маркет (4)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/ym-adv/campaigns/filter-values` | Значения для фильтров рекламных кампаний Яндекс Маркет <br>query: date_from, date_to | — | YmAdvFilterValuesDto |
| POST | `/ym-adv/campaigns/report` | Объединенный отчет по рекламным кампаниям Яндекс Маркет | — | YmAdvCampaignReportDto |
| GET | `/ym-adv/campaigns/{id}/filter-values` | Значения фильтров для конкретной кампании Яндекс Маркет <br>query: id, date_from, date_to | — | YmAdvSingleCampaignFilterValuesDto |
| POST | `/ym-adv/campaigns/{id}/full-report` | Полный отчет по рекламной кампании Яндекс Маркет <br>query: id | — | YmAdvCampaignFullReportDto |

## Прочие удержания (2)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/other-deduction/wb` | Список прочих удержаний <br>query: wbAccountId[], nmId[], typeId[], dateFrom, dateTo, page, limit | — | OtherDeductionListResponseDto |
| GET | `/other-deduction/wb/types` | Типы прочих удержаний | — | OtherDeductionTypesResponseDto |

## Комментарии (9)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/v1/comments` | Создать комментарий | CommentCreateRequestDto | — |
| DELETE | `/v1/comments` | Удалить комментарии | CommentDeleteRequestDto | — |
| POST | `/v1/comments/aggregations` | Получить агрегации по комментариям | CommentAggregationRequestDto | CommentAggregationResponseDto |
| POST | `/v1/comments/articles` | Список артикулов для select-формы | CommentArticlesRequestDto | CommentArticlesResponseDto |
| POST | `/v1/comments/chart-count-by-date` | Количество комментариев по датам | CommentChartCountByDateRequestDto | — |
| POST | `/v1/comments/count-by-articles` | Количество комментариев по артикулам | CommentCountByArticlesRequestDto | — |
| POST | `/v1/comments/list` | Получить список комментариев | CommentListRequestDto | CommentListResponseDto |
| PUT | `/v1/comments/{id}` | Обновить комментарий <br>query: id | CommentUpdateRequestDto | CommentDto |
| PATCH | `/v1/comments/{id}/favorite` | Переключить избранное <br>query: id | CommentToggleFavoriteRequestDto | CommentDto |

## Готовность данных (1)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| GET | `/v1/data-readiness` | Получить статус готовности данных по аккаунтам <br>query: accounts[], dataTypes[] | — | DataReadinessResponseDto |

## Подборка товаров репрайсера (8)

| M | Путь | Суть | Тело | Ответ |
|-|---|---|---|---|
| POST | `/v1/module-article` | Добавить товары в подборку модуля | — | — |
| DELETE | `/v1/module-article` | Убрать товары из подборки модуля | — | — |
| GET | `/v1/module-article/export` | Выгрузить подборку товаров модуля в xlsx <br>query: module | — | — |
| POST | `/v1/module-article/export` | Запустить выгрузку каталога товаров модуля в xlsx | — | ModuleArticleExportResponseDto |
| POST | `/v1/module-article/facets` | Фасеты панели выбора товаров модуля | — | ModuleArticleFacetsResponseDto |
| POST | `/v1/module-article/import-file` | Импортировать товары в подборку модуля из файла | — | ModuleArticleImportResultDto |
| POST | `/v1/module-article/list` | Каталог товаров, доступных модулю | — | — |
| GET | `/v1/module-article/stats` | Счётчики товаров модуля <br>query: module | — | ModuleArticleStatsDto |
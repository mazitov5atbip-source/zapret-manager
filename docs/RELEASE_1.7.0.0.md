# Zapret Manager 1.7.0.0 Stable Beta — сборка, проверка и ограничения

## Сборка EXE (Windows 11 x64)

```powershell
cd zapret-manager
pip install -r requirements-build.txt
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

`build.ps1` создаёт `dist\ZapretManager.exe` (PyInstaller onefile, `ZapretManager.spec`).
Установщик:

```powershell
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" installer.iss
```

Результат — `dist\ZapretManager-Setup-<версия>.exe`. Full-сборка — `dist\ZapretManager-Full.zip`
(папка `ZapretManager` с exe, `tools\BCUninstaller`, `README-Full.txt`).
Установка: `install.ps1` или установщик (в `%LOCALAPPDATA%\ZapretManager`).

## Результаты проверок

- `python -m pytest -q` — **77 passed** (включая `tests/test_stability_170.py`: состояния
  HEALTHY/DEGRADED/FAILED/UNKNOWN, YouTube без ложного успеха, классификация 403/410/429/5xx/
  reset/10054, Discord API/WS/CDN/voice, счётчики watchdog и изоляция сервисов, рейтинг,
  восстановление config.json, безопасная распаковка zip, защита активности, WARP-маршрут).
- Установлен `1.7.0.0`, стратегия `general (FAKE TLS AUTO ALT2)` — 97% (29/30), 677 мс;
  WARP `usque` (QUIC) поднят; Telegram MTProto предупреждение выводится один раз.
- Реальные диагностические функции: YouTube — HEALTHY (страница, превью, TLS-серверы,
  yt-dlp URL, медиа 128 КБ, TTFB/скорость), Discord — API/WS/CDN HEALTHY, голос UNKNOWN;
  DNS все ok; загрузка через WARP проверена.
- Короткий замер простоя (15 с): CPU ≈ 0.08% суммы по 12 ядрам (≈0.9% одного ядра),
  WorkingSet процесса менеджера ≈ 117 МБ (два процесса PyInstaller). Это краткий замер,
  а не 24–72-часовой прогон.

## План проверки 24–72 часа

1. Запустить `ZapretManager.exe` с включённым watchdog и WARP; оставить в трее.
2. Каждые 4 часа фиксировать: `logs\app-*.log` (WARN/ERROR, переподключения), вкладку
   «Диагностика» (CPU/RAM/потоки), статус `winws.exe` и `usque.exe`, доступность Discord/YouTube.
3. Проверить сценарии: сон/гибернация (пробуждение → пауза 8 с → проверка), смена Wi-Fi/Ethernet,
   полное отключение интернета на 1–2 минуты, убийство `winws.exe` вручную (аварийный перезапуск),
   остановка `usque.exe` (WARP переключает YouTube напрямую, без смены стратегии).
4. В активной игре/голосовом чате Discord убедиться, что переключения и перебор откладываются
   («защита активного соединения»), а падение winws восстанавливается.
5. По завершении: экспорт диагностики (вкладка «Диагностика» → «Экспорт диагностики»),
   сравнить число WARN/ERROR и отсутствие утечек потоков/памяти.

## Откат на 1.6.0.10

1. Скачать `ZapretManager-Setup-1.6.0.10.exe` (или `ZapretManager.exe`) из релиза `v1.6.0.10`.
2. Закрыть менеджер (трей → Выход), установить старую версию.
3. Конфиг обратно совместим (новые поля просто игнорируются). При необходимости заменить
   `%LOCALAPPDATA%\ZapretManager\config.json` резервной копией из `backup\config-before-*.json`.
4. Папка zapret откатывается кнопкой «Откатить zapret» или бэкапом `backup\zapret-*`.

## Оставшиеся ограничения

- Голосовой канал Discord (RTC) не проверяется достоверно без клиента/токена — всегда `UNKNOWN`;
  не выдаётся за рабочий.
- YouTube-диагностика использует yt-dlp: ошибка получения ссылки классифицируется как `UNKNOWN`
  (не сбой сервиса), поэтому при сломанном yt-dlp видео-компонент не считается подтверждённым.
- Защита активности автоматически распознаёт только полноэкранный режим и микрофон Discord
  (реестр Windows); стрим/демонстрация экрана/загрузка файлов недоступны как достоверные
  локальные признаки — используйте ручной переключатель.
- WARP-fallback обновлений зависит от запущенного `usque`; при его отсутствии остаются
  прямые источники/зеркала.
- PyInstaller onefile не подписан сертификатом; SHA-256 проверяется по данным релиза GitHub.
- Вкладка «Дополнения» объединяет GearUP/Netch и ссылку на каталог; элементы BCU также
  остаются в боковой панели (функциональность сохранена).

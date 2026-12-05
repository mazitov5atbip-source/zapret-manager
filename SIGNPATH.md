# Подпись через SignPath

Проект некоммерческий, поэтому используем бесплатную программу
[SignPath Foundation](https://signpath.org/) для open-source.

## 1. Регистрация проекта

1. Зарегистрируйтесь на https://signpath.io/.
2. Подайте заявку в **SignPath Foundation** (Open Source):
   - репозиторий: `https://github.com/mazitov5atbip-source/zapret-manager`;
   - лицензия: MIT;
   - сборка: GitHub Actions.
3. После одобрения создайте в SignPath:
   - **Project** с slug `zapret-manager`;
   - **Signing policy** с slug `release-signing`;
   - **Artifact configuration** с slug `exe`.
4. В настройках проекта укажите GitHub Actions как источник артефактов.

## 2. Секреты GitHub

В репозитории: **Settings → Secrets and variables → Actions → New repository secret**.

Добавьте:

| Secret | Где взять |
|---|---|
| `SIGNPATH_API_TOKEN` | SignPath → User settings → API tokens |
| `SIGNPATH_ORGANIZATION_ID` | SignPath → Organization settings |

Пока секретов нет, workflow собирает **неподписанный** exe как обычно.

## 3. Как работает workflow

`.github/workflows/ci.yml`:

1. Запускает тесты.
2. Собирает `dist\ZapretManager.exe`.
3. Загружает артефакт `ZapretManager-lite-unsigned`.
4. Если `SIGNPATH_API_TOKEN` задан — отправляет артефакт в SignPath,
   ждёт подпись и выкладывает `ZapretManager-lite` (подписанный).
5. Если токена нет — выкладывает исходный exe как `ZapretManager-lite`.

## 4. Проверка

После добавления секретов:

1. Запустите workflow **CI** вручную или сделайте push.
2. В логах появится шаг `Submit signing request to SignPath`.
3. В артефактах скачайте `ZapretManager-lite`.
4. Проверьте подпись на Windows:

```powershell
Get-AuthenticodeSignature .\ZapretManager.exe | Format-List Status, SignerCertificate
```

Ожидается `Status: Valid` и имя издателя SignPath.

## 5. Локальная подпись

Если есть PFX или сертификат в хранилище:

```powershell
powershell -ExecutionPolicy Bypass -File .\sign.ps1 `
  -Path dist\ZapretManager.exe `
  -Pfx .\codesign.pfx `
  -Password "пароль"
```

Или по отпечатку сертификата:

```powershell
.\sign.ps1 -Path dist\ZapretManager.exe -Thumbprint "ABCDEF..."
```

Проверка:

```powershell
.\verify.ps1 -Path dist\ZapretManager.exe
```

## Важно

- Самоподписанный сертификат не убирает SmartScreen у других пользователей.
- Бесплатная подпись SignPath выдаётся только для сборок из CI.
- После включения подписи артефакт `ZapretManager-lite` будет подписанным;
  Full-архив с BCU подписывается отдельно, если понадобится.

# Medusium

Независимый репозиторий системных пакетов для **Arch Linux / CachyOS x86_64**.
Первая поставка: `bundle-portal`, компонент хоста для запуска приложений Bundle.
Не зависит от Cutefish или Lawn.

| Пакет | Исходники | Версия |
|---|---|---|
| `bundle-portal` | [fakelog/Bundle](https://github.com/fakelog/Bundle/tree/49ccf117650d663a9f4588d1abf7e8b7f2d53f12) | `0.4.0rc2-1` (экспериментальная сборка 0.4.0-rc2) |

Пакет устанавливает `usr/bin/bundle-portal`, D-Bus activation-файл
`io.github.fakelog.Bundle.Portal.service` и лицензию. Доверенный runtime
встроен в бинарник, отдельные `bundle`, `bundle-runtime` и Qt-менеджер
не поставляются. Служба активируется автоматически в пользовательском D-Bus,
root-сервис не нужен. Для EROFS устанавливаются зависимости хоста; для
других форматов нужны соответствующие FUSE-драйверы. KDE AccessDialog
используется, если установлен backend, иначе используется GTK.

## Сборка

[Actions → Build and publish Medusium](https://github.com/repo-medusa/medusium/actions/workflows/build-packages.yml)
собирает пакет при пуше в main и при pull request. На ручном запуске также
можно собрать без публикации. Артефакт `packages-x86_64` содержит
`.pkg.tar.zst`, SHA-256, сведения о закреплённом исходнике Bundle и окружении.
В CI проверяются файлы из реального архива, `--version` и отказ opener
при открытии FIFO. Это не проверка графических диалогов или запуска
приложения в реальной сессии.

Локальная сборка в одноразовом контейнере:

```bash
mkdir -p incoming
docker run --rm \
  -v "$PWD/packaging:/src/packaging:ro" \
  -v "$PWD/ci:/src/ci:ro" \
  -v "$PWD/incoming:/out" \
  archlinux:base bash /src/ci/build-packages.sh
(cd incoming && sha256sum -c SHA256SUMS)
```

Или на Arch Linux установите сборочные зависимости через makepkg:

```bash
cd packaging/bundle-portal
makepkg -s
```

Сборка от непривилегированного пользователя. Upstream, Cargo.lock
и Rust 1.100.1 закреплены; системные пакеты Arch берутся из актуального
официального репозитория. Побайтовая воспроизводимость не заявляется.

## Lawn: отдельная сборка для тестирования

[Actions → Build Lawn compositor preview (unsigned)](https://github.com/repo-medusa/medusium/actions/workflows/build-lawn-preview.yml)
собирает настоящий Arch-пакет `lawn-compositor` из полного закреплённого
коммита, используя его собственный PKGBUILD и тесты. Артефакт
`lawn-compositor-preview-x86_64` не подписывается автоматически.
Проверенные артефакты могут быть вручную добавлены в подписанную базу
`medusium.db` как экспериментальные пакеты до квалификации нативной сессии.
Проверяется содержимое архива и запуск его бинарника в изолированном
headless Wayland, а также отказ при недоступном native DRM.
[Инструкция и условия переноса в подписанный репозиторий](packaging/lawn-compositor/README.md).

`lawn-panel` и `lawn-dock` также собираются отдельно: [Actions → Build Lawn shell previews (unsigned)](https://github.com/repo-medusa/medusium/actions/workflows/build-lawn-shell-preview.yml).
Это предварительные GUI-пакеты, а не подтверждённая совместная сессия.
[Точные рецепты и проверки](packaging/lawn-shell-preview/README.md).
Toolkit и Framework — зависимости Rust, не отдельные требуемые pacman runtime-пакеты.
Calculator распространяется как Bundle, не как обычный пакет pacman.

## Публикация подписанного репозитория (для сопровождающего)

Как в repo-medusa/cutefish, используются отдельные этапы сборки, подписи и
GitHub Pages. Настройте Settings → Pages → Source: GitHub Actions.
В environment `signing` задайте защищённый секрет `MEDUSA_SIGNING_KEY`
с отдельным приватным ключом Medusium Package Signing. В репозитории хранится только соответствующий публичный ключ; ключ Cutefish не используется. Секрет не передаётся сборщику. Не передавайте
приватный ключ в Git.

Ручной запуск **того же workflow** на `main` с параметром `publish=true`
расширяет уже подписанную базу, не заменяя ранее опубликованные архивы.
Обязателен `base_db_sha256` — точный SHA-256 текущей опубликованной
`medusium.db`. Укажите ID хотя бы одной успешной утверждённой сборки через
`compositor_run_id`, `dock_run_id`, `panel_run_id`. Проверяются точные ревизии,
успех соответствующего job, имя артефакта, архив, версия и SHA-256.
Перечень допущенных исходников и сборочных ревизий закреплён в
[`ci/promotion-plan.json`](ci/promotion-plan.json).
Существующий Bundle-архив и его подпись сохраняются побайтово; новые пакеты
подписываются, обе базы расширяются и заново подписываются. Публикация
останавливается при несовпадении текущей базы, ключа, источников или архива.
Повторный запуск, который мог бы заменить уже подписанную версию, запрещён.
Обновление существующей версии требует явно проверенного нового плана.
Подписанный `lawn-provenance.json` фиксирует опубликованные экспериментальные
пакеты, исходники и Actions jobs; отдельно сохранены данные сборок.
Экспериментальная подпись удостоверяет происхождение, а не готовность
нативной сессии к ежедневному использованию.
Если ключ или Pages ещё не настроены, подписанный репозиторий не доступен;
сборка артефакта устроена отдельно и не требует секретов.

## Подключение к Arch Linux (после успешной публикации)

Как в репозитории Cutefish, имеется установщик для Arch Linux / CachyOS x86_64:

```bash
curl -fsSL https://repo-medusa.github.io/medusium/install.sh | sudo bash
```

Он проверит полный отпечаток ключа и подпись базы, добавит только
`[medusium]`, сохранив копию исходного `pacman.conf`, и после подтверждения
предложит **полное обновление системы** и установку подписанного
`medusium/bundle-portal`. Не устанавливает экспериментальные пакеты Lawn,
не меняет другие репозитории и не выполняет частичное обновление. Требуется
интерактивный терминал.

Предпочтительный вариант — скачать скрипт, изучить его и только затем
выполнить:

```bash
curl -fsSL -o medusium-install.sh https://repo-medusa.github.io/medusium/install.sh
less medusium-install.sh
sudo bash medusium-install.sh
```

Если требуется только подключить репозиторий, без обновления базы и установки:

```bash
curl -fsSL https://repo-medusa.github.io/medusium/install.sh | sudo bash -s -- --repo-only
```

Установщик не переписывает корректную существующую секцию, а при конфликте
останавливается до изменения системы. Путь к резервной копии выводится при
добавлении секции. Для отключения удалите только секцию `[medusium]` вручную
или восстановите копию, если после её создания других изменений не было:
не откатывайте последующие изменения `pacman.conf`. Удаление секции не удаляет
уже установленные пакеты. Чтобы убрать доверие к отдельному ключу Medusium,
после отключения репозитория можно выполнить
`sudo pacman-key --delete B6E785567D738748313CB2E81B6342F65E523832`.

### Экспериментальные Lawn-пакеты

После опубликования проверьте доступные пакеты в подписанной базе и установите
только прошедшие сборочные проверки. Если все три уже опубликованы:

```bash
sudo pacman -Syu medusium/lawn-compositor medusium/lawn-dock medusium/lawn-panel
```

Если опубликована только часть, укажите только доступные имена. Сборки ещё
не квалифицированы как полноценная совместная рабочая сессия; не отключайте
существующий дисплей-менеджер и не удаляйте рабочую сессию Cutefish.
Репозиторий добавляет отдельный пункт Lawn в выборе Wayland-сессий.
Установщик по умолчанию не устанавливает или не включает Lawn автоматически.

### Ручное подключение

Сначала скачайте открытый ключ по адресу
`https://repo-medusa.github.io/medusium/medusium-key.asc` и сверьте полный
отпечаток с доверенным каналом Medusa:

```bash
curl -fsSLO https://repo-medusa.github.io/medusium/medusium-key.asc
gpg --show-keys --with-fingerprint medusium-key.asc
```

Ожидаемый отпечаток: `B6E785567D738748313CB2E81B6342F65E523832`.
Если он не совпал, не продолжайте. После независимой проверки:

```bash
sudo pacman-key --add medusium-key.asc
sudo pacman-key --lsign-key B6E785567D738748313CB2E81B6342F65E523832
```

В `/etc/pacman.conf` добавьте:

```ini
[medusium]
SigLevel = Required TrustedOnly
Server = https://repo-medusa.github.io/medusium/x86_64
```

После появления подписанной базы:

```bash
sudo pacman -Syu medusium/bundle-portal
bundle-portal --version
```

Открывать уже проверенный доверенный `.bundle` в пользовательском сеансе
можно через `bundle-portal open FILE.bundle`. Портал проверяет файл
и запускает своим runtime, не исполняя встроенный ELF. Ассоциация MIME
`application/vnd.bundle.package` с `bundle-portal open %f` настраивается
окружением ОС отдельно. Этот пакет не добавляет обработчики MIME, ярлыки
приложений и политики разрешений. За точными условиями согласия и требованиями
хоста см. [Bundle Portal](https://github.com/fakelog/Bundle/blob/49ccf117650d663a9f4588d1abf7e8b7f2d53f12/docs/bundle-portal.md).
Не запускайте неизвестные автономные ELF напрямую.

**Статус:** это кандидат 0.4.0-rc2, не стабильный 0.4.0. Работу настоящих
KDE/GTK диалогов и запуск на CachyOS/Cutefish необходимо отдельно проверить
в одноразовой VM; headless-сборка не подтверждает этот сценарий.

Лицензия исходного пакета — MIT, поставляется оригинальный LICENSE.

# Medusium

Репозиторий системных пакетов для Arch Linux / CachyOS (x86_64).

| Пакет | Исходники |
|---|---|
| `bundle` | Метапакет Bundle: CLI, portal, manager |
| `bundle-cli`, `bundle-portal`, `bundle-manager`, `bundle-runtime` | [fakelog/Bundle](https://github.com/fakelog/Bundle) |
| `lawn-desktop` | Метапакет: compositor, lawn-shell, lawn-settings (без собственных исполняемых файлов) |
| `compositor` (совместимость с `lawn-compositor`) | [os-medusa/lawn-compositor](https://github.com/os-medusa/lawn-compositor) |
| `lawn-settings` | [os-medusa/lawn-settings](https://github.com/os-medusa/lawn-settings) |
| `lawn-shell` | [os-medusa/lawn-shell](https://github.com/os-medusa/lawn-shell) |
| `lawn-auth` (экспериментальный, отдельная установка) | [os-medusa/lawn-auth](https://github.com/os-medusa/lawn-auth) |
| `lawn-calculator` | [os-medusa/calculator](https://github.com/os-medusa/calculator) |

## Сборка и публикация

Один workflow, как в [Cutefish](https://github.com/repo-medusa/cutefish): [Build and publish Medusium](https://github.com/repo-medusa/medusium/actions/workflows/build-packages.yml).

Запускается после push в main, по расписанию и вручную через **Run workflow**. Дополнительные параметры не требуются. Этапы: `resolve` → `prepare` → `build` → `sign` → `deploy`.

Один запуск обновляет исходные ревизии всех компонентов, последовательно собирает изменившиеся пакеты и публикует одну подписанную базу. Неизменившиеся пакеты переиспользуются. Compositor, Shell, Settings и метапакет публикуются только вместе в точных запланированных версиях; при сбое одного из них подписанная база не меняется. Для остальных пакетов сохраняется обычная политика отката к предыдущему подписанному пакету.

Рецепты располагаются в отдельных директориях `packaging/<package>`. Исходные ревизии и версии Lawn синхронизируются из main. Toolkit и Framework компилируются в составе приложений Rust, не отдельными runtime-пакетами; пустой lawn-core пока не имеет пакета. До компиляции выполняется одно разрешение зависимостей: Cargo.lock берётся из точного исходного дерева или генерируется для него. Фактический lock, его SHA256 и ревизии исходников сохраняются в артефактах и подписанном provenance. Для Shell проверяется также отдельный lock нативного GPUI overlay. Сборка фиксирует текущий коммит main при подготовке и выполняется через `makepkg --nocheck`, без ожидания тестового CI и без запуска дополнительных тестов. Новые коммиты не отменяют уже выбранный снимок. Новые пакеты подписываются перед публикацией GitHub Pages; в базе остаются только актуальные компоненты.

## Установка

Подключение репозитория:

```bash
curl -fsSL https://repo-medusa.github.io/medusium/install.sh | sudo bash
```

Обновление и установка доступных пакетов:

```bash
sudo pacman -Syu
sudo pacman -S lawn-desktop
```

Bundle устанавливается отдельно: `sudo pacman -S medusium/bundle`. Метапакет не содержит бинарников и зависит от `bundle-cli`, `bundle-portal` и `bundle-manager` одной версии. Отдельный статический `bundle-runtime` нужен только при создании переносимых пакетов; его можно установить дополнительно. В готовом `.bundle` он уже встроен. При каждой сборке выбирается текущий upstream main и фиксируется один SHA для всего набора. Все пять пакетов публикуются вместе или сохраняется прежняя подписанная версия; смешивать релизы нельзя. Установка не переключает сеанс и не назначает доверие издателям.

Метапакет `lawn-desktop` устанавливает compositor, lawn-shell и lawn-settings. Штатный сеанс запускает одну оболочку lawn-shell. Отдельные Dock, Panel и Launcher больше не входят в набор пакетов. Login/Lock остаются отдельными. Часть действий Launcher и настройки материалов пока недоступны.

Пакеты Lawn находятся в разработке. Сборка и проверка архивов не означают подтверждение полной нативной сессии. Обычный сеанс использует GLES; lawn-auth и lawn-calculator устанавливаются отдельно.

Для сопровождающих: GitHub Pages использует Actions, приватный ключ находится только в environment `signing` (`MEDUSA_SIGNING_KEY`). Не помещайте ключ в Git. Исходники и версии компонентов фиксируются в автоматически обновляемом `ci/promotion-plan.json`; метапакет `lawn-desktop` версионируется собственным PKGBUILD, а его происхождение фиксируется Git blob SHA этого рецепта. Публикуется актуальная версия каждого пакета, как в Cutefish.

BEGIN;

UPDATE subscription_settings
SET
    support_link = 'https://t.me/example_support_bot',
    is_show_custom_remarks = true,
    happ_announce = 'Если подписка не работает, нажмите «Обновить» ⟳. Если не помогло — откройте помощь. При истёкшей подписке войдите на сайт по email и продлите её.',
    custom_remarks = '{"expiredUsers":["⌛ Срок подписки истёк","Поддержка: t.me/example_support_bot"],"limitedUsers":["🚧 Лимит подписки исчерпан","Поддержка: t.me/example_support_bot"],"disabledUsers":["🚫 Подписка отключена","Поддержка: t.me/example_support_bot"],"emptyHosts":["Серверы временно недоступны","Обновите подписку","Поддержка: t.me/example_support_bot"],"HWIDMaxDevicesExceeded":["Достигнут лимит устройств","Поддержка: t.me/example_support_bot"],"HWIDNotSupported":["Приложение не поддерживает учёт устройств","Поддержка: t.me/example_support_bot"]}'::jsonb,
    updated_at = now()
WHERE uuid = '99999999-9999-4999-8999-999999999999';

COMMIT;

UPDATE subscription_settings
SET
    support_link = 'https://t.me/example_support_bot',
    is_show_custom_remarks = true,
    custom_remarks = replace(
        replace(
            custom_remarks::text,
            'Поддержка: t.me/resconnectsupport',
            'Поддержка: t.me/example_support_bot'
        ),
        'Помощь: vpn.example.com/help',
        'Поддержка: t.me/example_support_bot'
    )::jsonb;

SELECT support_link FROM subscription_settings LIMIT 1;

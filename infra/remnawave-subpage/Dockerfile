FROM remnawave/subscription-page@sha256:da5ee26ec70ecd81e57303993e8bfb74c8e52f2fa74644b84aad53324cde2e8c

COPY res-connect-logo.svg /opt/app/frontend/assets/favicon.svg
COPY favicon-*.png /opt/app/frontend/assets/
COPY res-connect-theme.css /tmp/res-connect-theme.css
COPY customize-app-config.mjs /tmp/customize-app-config.mjs

RUN set -eu; \
    node /tmp/customize-app-config.mjs /opt/app/frontend/assets/app-config.json; \
    rm /tmp/customize-app-config.mjs; \
    css_file="$(find /opt/app/frontend/assets -maxdepth 1 -type f -name 'index-*.css' | head -n 1)"; \
    test -n "$css_file"; \
    cat /tmp/res-connect-theme.css >> "$css_file"; \
    rm /tmp/res-connect-theme.css; \
    sed -i 's/#161B23/#090b0d/g' /opt/app/frontend/index.html; \
    sed -i 's|favicon\.svg|favicon.svg?v=res-connect-5|g; s|favicon-32x32\.png|favicon-32x32.png?v=res-connect-5|g; s|favicon-16x16\.png|favicon-16x16.png?v=res-connect-5|g; s|favicon-180x180\.png|favicon-180x180.png?v=res-connect-5|g; s|index-lJNLfc66\.css|index-lJNLfc66.css?v=res-connect-5|g' /opt/app/frontend/index.html

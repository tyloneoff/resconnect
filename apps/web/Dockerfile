FROM node:22-alpine AS build
WORKDIR /app
ARG NEXT_PUBLIC_DEVICE_ADDONS_ENABLED=false
ENV NEXT_PUBLIC_DEVICE_ADDONS_ENABLED=${NEXT_PUBLIC_DEVICE_ADDONS_ENABLED}
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN corepack enable && pnpm install --frozen-lockfile --ignore-scripts
COPY . .
RUN pnpm build
FROM node:22-alpine
WORKDIR /app
ARG NEXT_PUBLIC_DEVICE_ADDONS_ENABLED=false
ENV NODE_ENV=production \
    NEXT_PUBLIC_DEVICE_ADDONS_ENABLED=${NEXT_PUBLIC_DEVICE_ADDONS_ENABLED}
COPY --from=build /app/package.json /app/pnpm-lock.yaml ./
COPY --from=build /app/node_modules ./node_modules
COPY --from=build /app/.next ./.next
COPY --from=build /app/public ./public
CMD ["./node_modules/.bin/next", "start"]

FROM node:22.22.3-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build -- --configuration production

FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime

ARG GIT_SHA=unknown
LABEL org.opencontainers.image.source="https://github.com/Gopakumar7/MindzAssetManagementPlatform" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.title="MindZen ALCM Frontend"

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist/frontend/browser/ /usr/share/nginx/html/

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD wget --quiet --tries=1 --spider http://127.0.0.1:8080/ || exit 1

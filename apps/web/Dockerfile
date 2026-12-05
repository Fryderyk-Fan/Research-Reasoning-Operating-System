FROM node:20-alpine AS build
WORKDIR /app
COPY package.json ./
COPY apps/web/package.json ./apps/web/
RUN npm install --no-audit --no-fund
COPY apps/web ./apps/web
RUN cd apps/web && node ../../node_modules/typescript/bin/tsc -b && node ../../node_modules/vite/bin/vite.js build

FROM nginx:alpine
COPY --from=build /app/apps/web/dist /usr/share/nginx/html
COPY apps/web/nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80

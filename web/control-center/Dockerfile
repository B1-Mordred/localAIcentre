FROM node:22.24.0-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS build

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
ARG VITE_B1_API_BASE=
ARG VITE_B1_PUBLIC_API_BASE=https://api.ai.b1.germering
ENV VITE_B1_API_BASE=${VITE_B1_API_BASE}
ENV VITE_B1_PUBLIC_API_BASE=${VITE_B1_PUBLIC_API_BASE}
COPY index.html tsconfig.json vite.config.ts ./
COPY src ./src
RUN npm run build

FROM nginx:1.30.9-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce
COPY nginx.conf /etc/nginx/nginx.conf
COPY --from=build /app/dist /usr/share/nginx/html
USER nginx
EXPOSE 8080

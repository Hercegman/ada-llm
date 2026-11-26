# syntax=docker/dockerfile:1
ARG NODE_VERSION=26

# Stage 1: install all dependencies and compile TypeScript to dist/.
FROM node:${NODE_VERSION}-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY tsconfig.json tsconfig.build.json nest-cli.json ./
COPY src ./src
RUN npm run build

# Stage 2: production dependencies only.
FROM node:${NODE_VERSION}-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force

# Stage 3: the runtime image. No compiler, no dev tools, no secrets.
FROM node:${NODE_VERSION}-alpine
ENV NODE_ENV=production
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY --from=build /app/dist ./dist
COPY package.json ./
COPY public ./public
# The official image ships an unprivileged "node" user.
USER node
# Documentation only. The real port comes from BFF_PORT at run time.
EXPOSE 3000
CMD ["node", "dist/main.js"]

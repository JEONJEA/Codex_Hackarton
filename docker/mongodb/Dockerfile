ARG MONGO_VERSION=8.0.32
FROM mongo:${MONGO_VERSION}

# Credentials and database files are supplied at runtime, never baked in.
COPY init-app.js /docker-entrypoint-initdb.d/10-app.js
COPY healthcheck.js /opt/mongodb/healthcheck.js
HEALTHCHECK --interval=10s --timeout=5s --start-period=60s --retries=12 \
  CMD mongosh --quiet --norc --file /opt/mongodb/healthcheck.js || exit 1
CMD ["mongod", "--auth", "--bind_ip_all"]

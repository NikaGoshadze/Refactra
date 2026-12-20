FROM postgres:17.12-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325

# Keep PostgreSQL and its entrypoint intact. Accept superseding Alpine security revisions.
RUN apk add --no-cache --upgrade \
    'busybox>=1.38.0-r13' 'busybox-binsh>=1.38.0-r13' 'ssl_client>=1.38.0-r13' \
    'krb5-libs>=1.22.5-r0'

# Generic fallback Go sandbox. Kensho normally builds a per-repo image (see core/stack_detector.py);
# this one only provides the toolchain, modules are downloaded at run time into persistent volumes.
FROM golang:alpine

WORKDIR /repo
RUN apk add --no-cache git ca-certificates

# Allow Go to fetch the exact toolchain version declared in go.mod
ENV GOTOOLCHAIN=auto

CMD ["go", "version"]

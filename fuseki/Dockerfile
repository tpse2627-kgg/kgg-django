# There is no official image of Fuseki. This is a short version of the Dockerfile from
# Apache: https://repo1.maven.org/maven2/org/apache/jena/jena-fuseki-docker/6.2.0/
FROM eclipse-temurin:21-jre-alpine

WORKDIR /fuseki
# The checksum is the one of the file in the release that Apache signed.
ADD --checksum=sha256:2c92c598e65ab69d99820052e05f4277ed1d77980a8845f87545ad35b71a76ee \
    --chmod=644 \
    https://repo1.maven.org/maven2/org/apache/jena/jena-fuseki-server/6.2.0/jena-fuseki-server-6.2.0.jar \
    fuseki-server.jar
COPY config.ttl .

RUN adduser -D fuseki && mkdir data && chown fuseki data
USER fuseki
VOLUME /fuseki/data

EXPOSE 3030
# Fuseki without its web pages and without its admin API. --no-cors: web pages from other
# addresses cannot read the graph.
CMD ["java", "-cp", "fuseki-server.jar", "org.apache.jena.fuseki.main.cmds.FusekiServerPlainCmd", \
     "--config", "config.ttl", "--no-cors", "--ping", "--compact"]

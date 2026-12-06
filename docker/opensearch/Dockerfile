# OpenSearch with the security plugin on our own certificates and configuration.
# Pinned by tag and digest; see docker/README.md for why this version.
FROM opensearchproject/opensearch:2.19.6@sha256:be67c71b8d0e5edf1e9825145501c0136c3b8221206e1ce782ce17b04d0280b5

# AC-11.4.3: no demo installer in the image, and no demo security files or users.
RUN rm -f /usr/share/opensearch/plugins/opensearch-security/tools/install_demo_configuration.sh \
          /usr/share/opensearch/plugins/opensearch-security/tools/install_demo_configuration.bat \
 && rm -rf /usr/share/opensearch/config/opensearch-security

COPY --chown=1000:1000 opensearch.yml /usr/share/opensearch/config/opensearch.yml
COPY --chown=1000:1000 security/ /usr/share/opensearch/config/opensearch-security/
COPY --chown=1000:1000 --chmod=0755 entrypoint.sh /usr/local/bin/kras-opensearch-entrypoint.sh

ENV DISABLE_INSTALL_DEMO_CONFIG=true
ENTRYPOINT ["/usr/local/bin/kras-opensearch-entrypoint.sh"]
CMD ["opensearch"]

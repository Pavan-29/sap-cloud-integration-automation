"""
Adapter property builders.

Each function returns the flat key/value pairs CPI stores as `ifl:property`
elements on the message flow representing that adapter.

Property names, component versions and variant URIs here were taken from
a real SAP-generated .iflw, not guessed -- CPI's deploy validator rejects
unknown component variants outright. Adapters marked UNVERIFIED below
follow the same shape but their exact version/property set has not been
confirmed against a live deploy.
"""
from __future__ import annotations

from .metadata import adapter_props, check_known_keys

# Every adapter config also accepts 'system' (consumed by the caller to
# name the participant, not by the builder function itself) and
# 'extra_properties' (a passthrough escape hatch -- see each function).
_COMMON_KEYS = {"system", "extra_properties"}


def https_sender(config: dict, *, name: str, system: str) -> dict:
    """HTTPS sender. VERIFIED against a live tenant deploy.

    Note CPI calls the endpoint path `urlPath`, not `address`, and it must
    begin with '/'.
    """
    check_known_keys(
        config, {"path", "auth", "role", "csrf_protection", "max_body_size_mb"} | _COMMON_KEYS, "sender (HTTPS)"
    )
    path = config.get("path", "/endpoint")
    if not path.startswith("/"):
        path = "/" + path
    props = adapter_props(
        component_type="HTTPS",
        adapter_cname="sap:HTTPS",
        transport="HTTPS",
        message_protocol="None",
        direction="Sender",
        version="1.3.0",
        component_version="1.3",
        Name=name,
        system=system,
        urlPath=path,
        senderAuthType=config.get("auth", "RoleBased"),
        userRole=config.get("role", "ESBMessaging.send"),
        xsrfProtection="1" if config.get("csrf_protection") else "0",
        maximumBodySize=str(config.get("max_body_size_mb", 40)),
        clientCertificates="",
    )
    # Escape hatch: a property this toolkit doesn't model yet (e.g. one
    # discovered by reading a real SAP-exported .iflw) can be set directly
    # without a code change. Applied last so it can override a default.
    props.update(config.get("extra_properties") or {})
    return props


def sftp_sender(config: dict, *, name: str, system: str) -> dict:
    """SFTP sender (polling). UNVERIFIED -- shape follows the verified
    adapters but the version/property set has not been confirmed by a
    live deploy. Expect to adjust after first use."""
    check_known_keys(
        config,
        {
            "polling_interval_seconds", "cron", "host", "port", "directory", "file_name",
            "credential_name", "use_key", "processing_mode",
        } | _COMMON_KEYS,
        "sender (SFTP)",
    )
    interval = int(config.get("polling_interval_seconds", 300))
    cron = config.get("cron") or (
        f"0/{interval} * * * * ?" if interval < 60 else f"0 0/{max(1, interval // 60)} * * * ?"
    )
    props = adapter_props(
        component_type="SFTP",
        adapter_cname="sap:SFTP",
        transport="SFTP",
        message_protocol="File",
        direction="Sender",
        version="1.11.0",
        component_version="1.11",
        Name=name,
        system=system,
        host=config.get("host", ""),
        proxyPort=str(config.get("port", 22)),
        directory=config.get("directory", "/"),
        fileName=config.get("file_name", "*"),
        credentialName=config.get("credential_name", ""),
        authenticationMethod="Public Key" if config.get("use_key") else "User Password",
        postProcessing=config.get("processing_mode", "Delete File"),
        cronExpression=cron,
        scheduleKey="cron",
    )
    props.update(config.get("extra_properties") or {})
    return props


def http_receiver(config: dict, *, name: str, system: str) -> dict:
    """Outbound HTTP(S) call. VERIFIED against a live tenant deploy.

    CPI's receiver-side component is named HTTP (not HTTPS); the target
    URL simply uses an https:// scheme.
    """
    check_known_keys(
        config, {"address", "credential_name", "method", "timeout_ms", "proxy_type"} | _COMMON_KEYS, "receiver (HTTP)"
    )
    address = config.get("address", "")
    credential = config.get("credential_name", "")
    props = adapter_props(
        component_type="HTTP",
        adapter_cname="sap:HTTP",
        transport="HTTP",
        message_protocol="None",
        direction="Receiver",
        version="1.7.2",
        component_version="1.7",
        Name=name,
        system=system,
        httpAddressWithoutQuery=address,
        httpAddressQuery="",
        httpMethod=config.get("method", "POST"),
        httpRequestTimeout=str(config.get("timeout_ms", 60000)),
        httpShouldSendBody="true" if config.get("method", "POST").upper() != "GET" else "false",
        authenticationMethod="Basic" if credential else "None",
        credentialName=credential,
        proxyType=config.get("proxy_type", "default"),
        proxyHost="",
        proxyPort="",
        privateKeyAlias="",
        locationID="",
        methodSourceExpression="",
    )
    props.update(config.get("extra_properties") or {})
    return props


def mail_receiver(config: dict, *, name: str, system: str) -> dict:
    """Mail (SMTP) receiver. VERIFIED against a live tenant deploy.

    Uses its own component namespace/archive rather than the `sap` one.
    """
    check_known_keys(
        config,
        {
            "smtp_host", "smtp_port", "auth", "encryption", "credential_name", "from", "to", "cc", "bcc",
            "subject", "body", "content_type", "timeout_ms", "proxy_type",
        } | _COMMON_KEYS,
        "receiver (MAIL)",
    )
    host = config.get("smtp_host", "")
    port = config.get("smtp_port", 587)
    props = adapter_props(
        component_type="Mail",
        adapter_cname="sap:Mail",
        transport="SMTP",
        message_protocol="None",
        direction="Receiver",
        version="1.6.0",
        component_version="1.6",
        component_ns="com.sap.it.ide.mail.ui.namespace2",
        swcv_name="com.sap.it.ide.mail.ui.archive2",
        swcv_id="com.sap.it.ide.mail.ui.archive2",
        Name=name,
        system=system,
        server=f"{host}:{port}" if host else "",
        # CPI validates these against fixed enums -- lowercase spellings
        # are rejected ("Invalid value 'plain' entered in 'Authentication'")
        auth=config.get("auth", "Plain"),
        ssl=config.get("encryption", "STARTTLS"),
        user=config.get("credential_name", ""),
        **{"from": config.get("from", "")},
        to=config.get("to", ""),
        cc=config.get("cc", ""),
        bcc=config.get("bcc", ""),
        subject=config.get("subject", "Integration alert"),
        body=config.get("body", "${property.CamelExceptionCaught}"),
        content_type=config.get("content_type", "text/plain"),
        content_encoding="UTF-8",
        timeout=str(config.get("timeout_ms", 30000)),
        proxyType=config.get("proxy_type", "Internet"),
        **{
            "encrypt.type": "none",
            "encrypt.smime.algorithm": "aes",
            "encrypt.smime.aes.keysize": "128",
            "encrypt.smime.des.keysize": "128",
            "encrypt.smime.keys": "",
            "signature.smime.table": "",
            "signature.smime.clearText": "1",
            "keep_attachments": "0",
        },
        attachments="",
        locationId="",
    )
    props.update(config.get("extra_properties") or {})
    return props


_SENDER_BUILDERS = {"HTTPS": https_sender, "SFTP": sftp_sender}
_RECEIVER_BUILDERS = {
    "HTTPS": http_receiver,   # alias: CPI's receiver component is "HTTP"
    "HTTP": http_receiver,
    "MAIL": mail_receiver,
}

VERIFIED_SENDERS = {"HTTPS"}
# MAIL generates correctly-structured XML but is NOT verified: CPI rejects
# its Authentication/Protection/Proxy Type enum spellings on a live deploy
# (see mail_receiver's docstring and specs/example_mail_alert.yaml).
VERIFIED_RECEIVERS = {"HTTPS", "HTTP"}


def supported_senders() -> dict[str, bool]:
    """Sender adapter name -> whether it's verified against a live deploy.
    Single source of truth for the CLI's `capabilities` command."""
    return {name: name in VERIFIED_SENDERS for name in sorted(_SENDER_BUILDERS)}


def supported_receivers() -> dict[str, bool]:
    """Receiver adapter name -> whether it's verified against a live deploy."""
    return {name: name in VERIFIED_RECEIVERS for name in sorted(_RECEIVER_BUILDERS)}


def build_sender(adapter: str, config: dict, *, name: str, system: str) -> dict:
    adapter = adapter.upper()
    if adapter not in _SENDER_BUILDERS:
        raise ValueError(
            f"Unsupported sender adapter '{adapter}'. Supported: {sorted(_SENDER_BUILDERS)}"
        )
    return _SENDER_BUILDERS[adapter](config, name=name, system=system)


def build_receiver(adapter: str, config: dict, *, name: str, system: str) -> dict:
    adapter = adapter.upper()
    if adapter not in _RECEIVER_BUILDERS:
        raise ValueError(
            f"Unsupported receiver adapter '{adapter}'. Supported: {sorted(_RECEIVER_BUILDERS)}"
        )
    return _RECEIVER_BUILDERS[adapter](config, name=name, system=system)

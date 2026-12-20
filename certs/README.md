# GigaChat trust certificate

`russian_trusted_root_ca.crt` is the public Russian Trusted Root CA certificate required to verify the TLS chain used by GigaChat endpoints.

- Official download: https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt
- Sber certificate instructions: https://developers.sber.ru/docs/ru/gigachat/certificates
- SHA-256 fingerprint: `D2:6D:2D:02:31:B7:C3:9F:92:CC:73:85:12:BA:54:10:35:19:E4:40:5D:68:B5:BD:70:3E:97:88:CA:8E:CF:31`
- Certificate validity: 2022-03-01 through 2032-02-27 (UTC)

The Docker image installs this certificate in the system trust store. TLS certificate verification remains enabled.

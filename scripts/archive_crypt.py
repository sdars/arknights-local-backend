#!/usr/bin/env python3
"""Authenticated encryption for large local archives.

Format: b'ARKBK1\0' + salt(16) + nonce(12) + ciphertext + tag(16).
Key: PBKDF2-HMAC-SHA256(passphrase, salt, 200000) -> 32 bytes; AES-256-GCM.
The passphrase is read from ARK_ARCHIVE_PASSPHRASE, never from argv.
"""

from __future__ import annotations

import argparse
import os
import sys

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

MAGIC = b'ARKBK1\x00'
SALT_LEN = 16
NONCE_LEN = 12
TAG_LEN = 16
CHUNK = 1024 * 1024
ITERATIONS = 200_000


def derive(passphrase: str, salt: bytes) -> bytes:
    return PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS
    ).derive(passphrase.encode('utf-8'))


def encrypt(src: str, dst: str, passphrase: str) -> None:
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = derive(passphrase, salt)
    enc = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    with open(src, 'rb') as fin, open(dst, 'wb') as fout:
        fout.write(MAGIC + salt + nonce)
        while True:
            chunk = fin.read(CHUNK)
            if not chunk:
                break
            fout.write(enc.update(chunk))
        fout.write(enc.finalize())
        fout.write(enc.tag)


def decrypt(src: str, dst: str, passphrase: str) -> None:
    total = os.path.getsize(src)
    header = len(MAGIC) + SALT_LEN + NONCE_LEN
    if total < header + TAG_LEN:
        raise ValueError('archive too short')
    with open(src, 'rb') as fin:
        if fin.read(len(MAGIC)) != MAGIC:
            raise ValueError('not an ARKBK1 archive')
        salt = fin.read(SALT_LEN)
        nonce = fin.read(NONCE_LEN)
        key = derive(passphrase, salt)
        dec = Cipher(algorithms.AES(key), modes.GCM(nonce)).decryptor()
        remaining = total - header - TAG_LEN
        with open(dst, 'wb') as fout:
            while remaining:
                chunk = fin.read(min(CHUNK, remaining))
                if not chunk:
                    raise ValueError('truncated archive')
                remaining -= len(chunk)
                fout.write(dec.update(chunk))
            tag = fin.read(TAG_LEN)
            if len(tag) != TAG_LEN:
                raise ValueError('missing authentication tag')
            fout.write(dec.finalize_with_tag(tag))


def main() -> int:
    ap = argparse.ArgumentParser(description='AES-256-GCM archive encryption')
    ap.add_argument('action', choices=('encrypt', 'decrypt'))
    ap.add_argument('src')
    ap.add_argument('dst')
    args = ap.parse_args()
    passphrase = os.environ.get('ARK_ARCHIVE_PASSPHRASE', '')
    if len(passphrase) < 16:
        print('ARK_ARCHIVE_PASSPHRASE must be at least 16 characters', file=sys.stderr)
        return 2
    if args.action == 'encrypt':
        encrypt(args.src, args.dst, passphrase)
    else:
        decrypt(args.src, args.dst, passphrase)
    print(f'{args.action}ed {args.src} -> {args.dst}')
    return 0


if __name__ == '__main__':
    sys.exit(main())


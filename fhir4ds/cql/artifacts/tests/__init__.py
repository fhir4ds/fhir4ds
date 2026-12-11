"""Artifact-distribution tests (FDD §6).

No test here touches the network: every fixture is synthesised in ``tmp_path``
(tarballs via stdlib ``tarfile``, feeds as XML bytes), and no fixture tarball is
committed (INV-6).
"""

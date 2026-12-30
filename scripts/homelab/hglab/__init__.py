# SPDX-License-Identifier: AGPL-3.0-or-later
"""The homelab repository's hooks, worker and cleanup: the modules they share.

The scripts beside this package (``pre-receive``, ``post-receive``, ``worker``, ``sync``,
``cleanup``, ``run-exec``, ``publish-cache``) are what the repository's machine
installs, ``runner`` (with ``shard-run``, which it runs inside a test container) is
what each machine that runs for it installs, and ``hg-approve`` is what the owner
runs in a clone; each is a few lines that
call into here. Standard library only: the machine that holds the repository
installs nothing for them.

Where each rule lives:

* :mod:`hglab.policy`      who may push which ref (the ``pre-receive`` guard)
* :mod:`hglab.hooks`       the two hooks: refuse, and enqueue
* :mod:`hglab.jobqueue`    the queue between the hook and the worker
* :mod:`hglab.codeowners`  which changed files need the owner's approval
* :mod:`hglab.worker`      test a branch, then move the trunk or say why not
* :mod:`hglab.execrun`     the one ``woodpecker exec`` invocation, and its result
* :mod:`hglab.approvals`   what an approval is of, when it counts, how it is spent
* :mod:`hglab.approve`     ``hg-approve``: the owner sees the diff, answers, and pushes
* :mod:`hglab.sync`        GitHub's trunk catches up with this one, by the same commits
* :mod:`hglab.forge`       what the sync job asks of GitHub's API, and the token
* :mod:`hglab.cleanup`     the daily removal of old refs
* :mod:`hglab.cachepub`    the package cache as a ref: published here, taken by a runner
* :mod:`hglab.runner`      a machine that claims shares of jobs, runs them, and answers
* :mod:`hglab.config`      the machine's settings
"""

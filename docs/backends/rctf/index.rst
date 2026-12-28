``rctf`` --- rCTF
=================

This backend deploys challenges to rCTF_. The options ``url`` and ``token``
specify the URL of the rCTF instance and the token of the admin account to use,
respectively. Both of these will be set from the environment variables
``RCDS_RCTF_URL`` and ``RCDS_RCTF_TOKEN`` respectively, if they exist.
Challenges with a ``value`` set are assumed to be statically-scored; all other
challenges are dynamically-scored according to the global ``scoring`` config
(between ``scoring.minPoints`` and ``scoring.maxPoints``). rCTF does not support
regex flags.

.. _rCTF: https://rctf.redpwn.net/

The ``sortOrder`` option allows you to automatically set the ``sortWeight``
fields on challenges based on an ordering provided in this key. Listed
challenges are assigned a ``sortWeight`` equal to its index in the array
multiplied by -1. This means that if all the challenges have the same score and
solve count, they will be displayed with the first element of the array at the
top.

Additional Challenge Properties
-------------------------------

``author`` and ``category`` are required.

``tiebreakEligible`` (bool): whether or not this challenge factors into time-based
tiebreakers. Defaults to ``true``.

``sortWeight`` (number): rCTF sort weight parameter. Ignored if the challenge is
listed in the global ``sortOrder`` option. Defaults to ``0``.

``adminBot`` (object or null, rCTF v2 only): the challenge's admin bot handler.
Provide exactly one of:

- ``code``: the handler's TypeScript source, inline.
- ``file``: path to the handler source, relative to the challenge directory.

Set ``template: true`` to render the source as a Jinja template with the same
context as the description (for example ``{{ challenge.id }}`` or ``{{ host }}``).
It defaults to ``false`` because handler code often contains ``{{`` or ``{%``.

The handler is uploaded through rCTF's v2 admin API after the rest of the
challenge, and rCTF validates it with the admin bot worker; a rejected handler
stops the deploy with rCTF's error message. Leaving ``adminBot`` out keeps
whatever handler rCTF already has (for example one set in the admin UI), while
``adminBot: null`` removes it.

.. code-block:: yaml

    adminBot:
      file: admin-bot.ts
      template: true

The handler source is visible to players, so read the flag from
``ctx.job.flags`` instead of writing it into the code.

Secrets such as an admin password go in ``adminBot.environment`` instead, and
the handler reads them from ``process.env``. These variables are never sent to
rCTF: the ``k8s`` backend writes them to a Kubernetes Secret for the admin bot
worker, which needs its ``rctfAdminBotEnvironment`` option (see
:ref:`backends/k8s#rctf-admin-bot`).

.. code-block:: yaml

    # example challenge.yaml (for purell)
    adminBot:
      file: admin-bot.ts
      environment:
        CHALL_PURELL_ADMINPW: "..."

A deploy that sets these variables without that option fails.

``instancerConfig`` (object or null, rCTF v2 only): lets players start their own
instance of the challenge through one of rCTF's instancers. This is unrelated to the
``instancer`` backend and its ``instancer`` property, which is the old instancer we
were using (https://github.com/pbrucla/cyber-instancer).

A minimal useful instancer configuration would be as follows

.. code-block:: yaml

    extraBuilds:
      app: ./app

    instancerConfig:
      instancer: k8s
      timeoutMilliseconds: 600000
      config:
        pods:
          - name: app
            ports:
              - port: 8080
            spec:
              containers:
                - name: app
                  image: { rcdsImage: app }
      expose:
        - kind: https
          hostPrefix: my-web-chall
          containerName: app
          containerPort: 8080

- ``instancer`` (required): name of the instancer, as configured in rCTF.
- ``timeoutMilliseconds`` (required): how long an instance lives.
- ``config`` (required): the instancer provider's own config. rCTF validates it, and
  a rejected config stops the deploy with rCTF's error message.
- ``challengeIntegrationId``: defaults to the challenge's ``id``.
- ``extendable``: whether players can extend an instance. Defaults to ``true``.
- ``expose``: ports to expose. ``shouldDisplay`` defaults to ``true`` on each. For
  the Kubernetes instancer, ``containerName`` is the name of the pod.

For the Kubernetes instancer, the ``config`` field of ``instancerConfig`` allows for significant
deployment flexibility through the customization of the Kubernetes manifest, such as

.. code-block:: yaml

      config:
        pods:
          - name: app
            ports:
              - port: 8080
                protocol: TCP
            spec:
              containers:
                - name: app
                  image: { rcdsImage: app }
                  resources:
                    limits:
                      cpu: 500m
                      memory: 128Mi
                  env:
                    - name: FLAG
                      valueFrom:
                        fieldRef:
                          fieldPath: metadata.annotations['rctf.osec.io/flag']

Specifically, for the Kubernetes instancer, ``config`` has these fields:

- ``pods`` (optional): list of pods to run. Technical optional, but pls set this, since
  without it rCTF runs a demo pod (``traefik/whoami``). Each pod has:

  - ``name`` (required): other pods in the instance connect to it by this name.
  - ``ports`` (required): ports to open to the other pods and to ``expose``. Use ``[]``
    if nothing connects to the pod. Each entry has:

    - ``port`` (required)
    - ``protocol`` (optional): ``TCP``, ``UDP`` or ``SCTP``. Defaults to ``TCP``.
    - ``targetPort`` (optional): port the container listens on. Defaults to ``port``.
    - ``name`` (optional): Kubernetes requires one if the pod has more than one port.

  - ``spec`` (required): a Kubernetes PodSpec. It needs ``containers``, where ``name``
    and ``image`` are required and the rest is optional, such as ``env``, ``command``,
    ``args`` and ``resources``. Currently, there are no CPU or memory limits unless
    ``resources`` sets them.
  - ``egress`` (optional): whether the pod can access the Internet. Defaults to
    ``false``.
  - ``labels`` (optional): extra labels for the pod.

Build images with ``extraBuilds``, which pushes them without deploying them. Anywhere
in ``config``, ``{ rcdsImage: <name> }`` is replaced with the full tag of that
``extraBuilds`` entry. The instancer's cluster has to be able to pull it.

With ``rcds deploy --no-docker``, an ``instancerConfig`` that uses ``rcdsImage`` is
not uploaded, since the image may not have been pushed.

Options Reference
-----------------

.. jsonschema:: ../../../rcds/backends/rctf/options.schema.yaml

Raw schema:

.. literalinclude:: ../../../rcds/backends/rctf/options.schema.yaml
    :language: yaml

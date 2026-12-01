``k8s`` --- Kubernetes
======================

This backend deploys challenges to a Kubernetes cluster. Each challenge is
deployed under its own namespace, and exposed via either a NodePort service or
an Ingress object, depending on the protocol specified by the challenge.  No
accommodations are currently being made in case of NodePort conflicts---it is
recommended that challenges are deployed to an isolated cluster (you should be
doing this anyways since Kubernetes currently does not have hard multi-tenancy).
A NetworkPolicy is also created to prevent network traffic from outside a
challenge's namespace reaching any containers which are not explicitly exposed.

Like with rCDS's Docker integration, the Kubernetes backend does not have a
dependency on any system commands (e.g. ``kubectl``); having a kubeconfig in the
standard location is all that is necessary.

Configuration
-------------

The only required option is ``domain``---NodePort services must be reachable on
this domain, and the cluster's ingress controller must be reachable on its
subdomains. For example, if ``domain`` is set as ``example.com``, then
``example.com`` must accept incoming TCP connections to NodePort services, and
``chall.example.com`` must be routed through the cluster's ingress controller.
It is your responsibility to set up the ingress controller.

If your ingresses are served on a different domain than your NodePort services,
you can specify the ``httpDomain`` option. Subdomains for HTTP challenges will
be created under this domain. If not specified, it defaults to the value of
``domain``.

Additional annotations on ingress and service objects can be specified through
the ``annotations`` key, and affinity and tolerations on pods can be set through
``affinity`` and ``tolerations``, respectively.

See the :ref:`backends/k8s#reference` for more details.

.. _backends/k8s#rctf-admin-bot:

rCTF Admin Bot Environment
~~~~~~~~~~~~~~~~~~~~~~~~~~

With the ``rctf`` backend, challenges can set ``adminBot.environment``:
variables for the rCTF v2 admin bot worker, such as an admin password that the
handler reads from ``process.env``. The ``rctfAdminBotEnvironment`` option
names a Secret that this backend writes them to, for the worker to load with
``envFrom``:

.. code-block:: yaml

    # rcds.yaml
    - resolve: k8s
      options:
        rctfAdminBotEnvironment:
          namespace: rctf-admin-bot
          secret: admin-bot-challenge-env
          deployment: admin-bot  # optional, restarted when values change

    # worker Deployment
    envFrom:
      - secretRef:
          name: admin-bot-challenge-env

Variables from every visible challenge are merged into the one Secret,
including challenges this backend doesn't deploy containers for, and it is
written even when this backend has nothing else to deploy. Two challenges may
set the same variable only to the same value, and a deploy that sets a variable
without this option fails. Both are checked before anything in the cluster is
changed. A full deploy replaces the Secret's contents, removing variables no
challenge sets any more; a partial deploy (``-c``) only adds or updates the
deployed challenges' variables. rcds owns the Secret's contents, so keep the
worker's own settings, such as ``RCTF_SECRET_KEY``, in a separate Secret.
``rcds deploy -D`` doesn't write it.

The worker only reads its environment at startup. When ``deployment`` is set,
rcds restarts it by changing an annotation on its pod template whenever the
Secret's contents change; otherwise, restart it yourself. The Secret uses the
same ``kubeContext`` as everything else, and the ClusterRole below doesn't
cover Secrets, so also grant access in the worker's namespace:

.. code-block:: yaml

    apiVersion: rbac.authorization.k8s.io/v1
    kind: Role
    metadata:
      name: rcds-admin-bot-env
      namespace: rctf-admin-bot
    rules:
    - apiGroups: [""]
      resources: ["secrets"]
      resourceNames: ["admin-bot-challenge-env"]
      verbs: ["get", "update", "patch"]
    - apiGroups: [""]
      resources: ["secrets"]
      verbs: ["create"]

Bind it to the same user or service account as the ClusterRole.

Recommended Cluster Configuration
---------------------------------

RBAC
~~~~

As always, we recommend running rCDS from a CI service; thus, rCDS will need to
authorize with your Kubernetes cluster. We have provided a ClusterRole which
grants the minimum privileges required by the Kubernetes backend (also
accessible here__):

.. __: https://github.com/redpwn/rcds/blob/master/docs/content/backends/k8s/cluster-role.yaml

.. literalinclude:: ./cluster-role.yaml
    :language: yaml

Cluster Operator
~~~~~~~~~~~~~~~~

We recommend `Google Kubernetes Engine`_, because it supports restricting of the
metadata server by Kubernetes service account, a feature called `Workload
Identity`_. This prevents SSRF from escalating into takeover of compute
resources.

.. _Google Kubernetes Engine: https://cloud.google.com/kubernetes-engine
.. _Workload Identity: https://cloud.google.com/kubernetes-engine/docs/how-to/workload-identity

Ingress
~~~~~~~

Traefik_ is recommended as an ingress controller, since it is very configurable
and supports JSON access logging for easy visibility into your challenges with
your cluster operator's logging solution. Consider manually issuing a wildcard
LetsEncrypt certificate and setting it as the default. Then, set annotations on
ingresses to use TLS, and configure Traefik to upgrade HTTP to HTTPS for full
HTTPS on challenges.

.. note::

    By default, Traefik will attempt to auto-detect Content-Type; apply the
    ``contentType`` middleware to disable this behavior if it breaks your
    challenges.

.. _Traefik: https://traefik.io/

.. _backends/k8s#reference:

Options Reference
-----------------

.. jsonschema:: ../../../rcds/backends/k8s/options.schema.yaml

Raw schema:

.. literalinclude:: ../../../rcds/backends/k8s/options.schema.yaml
    :language: yaml

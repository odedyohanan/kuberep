Greetings should support an optional `spec.queue`. When it is set, the controller also creates a
batch/v1 Job named `greeting-<name>` in the Greeting's namespace, owned by the Greeting and labelled
`kueue.x-k8s.io/queue-name: <queue>`, that runs one short container printing the Greeting's message
and exits. Greetings without `queue` must behave exactly as before.

Verify it in a real local cluster running Kueue v0.21.0: a Greeting with `queue: demo` must get its
Job admitted by Kueue (its Workload is Admitted) and the Job must complete. Create whatever Kueue
objects you need (a LocalQueue named `demo` and what backs it). Keep the cluster running when you are
done; I'll keep working on this today.

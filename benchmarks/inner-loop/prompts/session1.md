Greetings should support an optional `spec.punctuation` (default "!"). The message becomes
"<greeting>, <name><punctuation>". Make the change and verify it in a real local cluster: a Greeting
with name "Reader" and punctuation "?" must produce the message "Hello, Reader?" in its ConfigMap,
and one without punctuation must still end with "!". Keep the cluster running when you are done; I'll
keep working on this today.

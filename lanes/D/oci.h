#ifndef BKD_OCI_H
#define BKD_OCI_H

// Verify the OCI image layout directory and unpack the image for this host
// into the existing empty directory ./root. overrides is a JSON object
// {"entrypoint":[...],"args":[...]}. Returns 0. Exits with a message on failure.
int oci_prepare(const char *layout, const char *overrides);

// Replace a forked child with the prepared command. The caller has already
// entered the root, changed to / and set up descriptors 0-2. Never returns.
void oci_exec(void);

#endif

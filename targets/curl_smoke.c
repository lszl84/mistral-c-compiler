#include <curl/curl.h>
#include <stdio.h>

int main(void) {
    void *easy;
    const char *version;

    if (curl_global_init(CURL_GLOBAL_DEFAULT) != 0) return 1;
    easy = curl_easy_init();
    if (!easy) return 2;
    version = curl_version();
    if (!version) return 3;
    printf("%s\n", version);
    curl_easy_cleanup(easy);
    curl_global_cleanup();
    return 0;
}

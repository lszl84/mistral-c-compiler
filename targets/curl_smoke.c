#include <curl/curl.h>
#include <stdio.h>
#include <string.h>

int main(void) {
    void *easy;
    const char *version;
    const curl_version_info_data *info;

    if (curl_global_init(CURL_GLOBAL_DEFAULT) != 0) return 1;
    easy = curl_easy_init();
    if (!easy) return 2;
    version = curl_version();
    if (!version) return 3;
    info = curl_version_info(CURLVERSION_NOW);
    if (!info || !info->version || strcmp(info->version, LIBCURL_VERSION) != 0) return 4;
    if (!info->host) return 5;
    printf("%s\n", version);
    curl_easy_cleanup(easy);
    curl_global_cleanup();
    return 0;
}

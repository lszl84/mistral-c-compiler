/* C ordinary identifiers share a namespace with typedef names. */
typedef struct Node { int value; } Node;
typedef int TypedefName;

static int prototype_scope(void) {
    void declaration(int TypedefName);
    TypedefName value = 7;
    return value;
}

static int inner_typedef(int TypedefName) {
    typedef int TypedefName;
    TypedefName value = 9;
    return value;
}

struct MemberNamespace { int TypedefName; };

static int enumerator_namespace(void) {
    enum { TypedefName = 11 };
    return TypedefName;
}

int main(void) {
    Node node = { 13 };
    Node *tm = &node;
    if (((const Node *)(tm))->value != 13) return 1;
    if (prototype_scope() != 7) return 2;
    if (inner_typedef(0) != 9) return 3;
    if (enumerator_namespace() != 11) return 4;
    {
        int TypedefName = 15;
        if (TypedefName != 15) return 5;
    }
    return 0;
}

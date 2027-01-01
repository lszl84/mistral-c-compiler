int main(void)
{
    char first[4] = "abc";
    char second[4] = "xyz";
    int choose_first = 1;
    char *selected = choose_first ? first : second;
    char *other = choose_first ? second : first;

    if (selected != first || selected[0] != 'a' || selected[1] != 'b')
        return 1;
    if (other != second || other[0] != 'x' || other[1] != 'y')
        return 2;
    return 0;
}
